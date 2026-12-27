"""Satori 协议传输引擎：WebSocket 收事件 + HTTP 发消息。

对外由 :class:`palladium.api.PalladiumAPI` 包装，本模块不暴露给业务插件直接使用。
"""

import json
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, List, Optional

import requests

try:
	import websocket  # websocket-client
except ImportError:  # pragma: no cover
	websocket = None  # type: ignore


class SatoriError(RuntimeError):
	pass


_XML_ESCAPE_TABLE = str.maketrans({"&": "&amp;", "<": "&lt;", ">": "&gt;"})
_PING_INTERVAL = 10.0
_HEARTBEAT_TIMEOUT = 30.0
_CHANNEL_TTL = 30.0


def escape_satori_text(text: str) -> str:
	"""把纯文本转义为可安全放入 Satori ``message.content``（XML 片段）的形式。

	Satori content 是 XML；``<Bingo-玩家>`` 这类内容会被当作标签吞掉。先转 ``&`` 避免二次转义。
	"""
	if not text:
		return ""
	return str(text).translate(_XML_ESCAPE_TABLE)


class SatoriClient:
	def __init__(self, settings, on_event: Callable[[dict], None], logger, debug: bool = False):
		self.settings = settings
		self.on_event = on_event
		self.logger = logger
		self.debug = bool(debug)
		self._stop = threading.Event()
		self._recv_thread: Optional[threading.Thread] = None
		self._send_thread: Optional[threading.Thread] = None
		self._out_queue: "queue.Queue" = queue.Queue(maxsize=256)
		self._ws = None
		self._session: Optional[requests.Session] = None
		self._session_lock = threading.Lock()
		self._channel_name_cache: dict = {}
		self._channel_name_ts: dict = {}
		self._pending_lookups = set()
		self._channel_name_lock = threading.RLock()
		self._channel_pool: Optional[ThreadPoolExecutor] = None
		self.connected = False
		self.logins: List[dict] = []
		self._identity = (None, None)
		self._apply_login()
		self.reconnect_exhausted = False

	def _detail(self, message: str) -> None:
		if self.debug:
			self.logger.info(message)
		else:
			self.logger.debug(message)

	@property
	def http_base(self) -> str:
		scheme = "https" if self.settings.secure else "http"
		return f"{scheme}://{self.settings.host}:{self.settings.port}"

	@property
	def ws_url(self) -> str:
		scheme = "wss" if self.settings.secure else "ws"
		return f"{scheme}://{self.settings.host}:{self.settings.port}/v1/events"

	@property
	def platform(self) -> Optional[str]:
		return self._identity[0]

	@property
	def self_id(self) -> Optional[str]:
		return self._identity[1]

	@staticmethod
	def _login_identity(login: dict):
		user = login.get("user")
		uid = user.get("id") if isinstance(user, dict) else None
		return str(login.get("platform") or ""), str(uid) if uid is not None else ""

	def _apply_login(self) -> None:
		platform = str(self.settings.platform or "")
		uid = str(self.settings.self_id or "")
		identity = (platform or None, uid or None)
		for login in self.logins:
			p, user_id = self._login_identity(login)
			if not p or not user_id or (platform and platform != p) or (uid and uid != user_id):
				continue
			identity = (p, user_id)
			break
		with self._channel_name_lock:
			if identity != self._identity:
				self._identity = identity
				self._channel_name_cache.clear()
				self._channel_name_ts.clear()

	def start(self) -> None:
		if websocket is None:
			raise SatoriError("缺少依赖 websocket-client，请先 pip install websocket-client")
		self._stop.clear()
		self.reconnect_exhausted = False
		self._session = requests.Session()
		self._channel_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="Palladium-Lookup")
		self._send_thread = threading.Thread(target=self._send_loop, name="Palladium-HTTP", daemon=True)
		self._send_thread.start()
		self._recv_thread = threading.Thread(target=self._recv_loop, name="Palladium-WS", daemon=True)
		self._recv_thread.start()

	def stop(self) -> None:
		self._stop.set()
		self.connected = False
		with self._channel_name_lock:
			pool = self._channel_pool
			self._channel_pool = None
		if pool is not None:
			pool.shutdown(wait=False)
		try:
			self._out_queue.put_nowait(None)
		except queue.Full:
			pass  # The sender will see _stop before taking the next item.
		ws = self._ws
		if ws is not None:
			try:
				ws.abort()
			except OSError:
				pass  # The receive thread may already have closed the socket.
		with self._session_lock:
			session = self._session
			self._session = None
		if session is not None:
			session.close()

	def _get_session(self) -> Optional[requests.Session]:
		with self._session_lock:
			return self._session

	def _session_headers(self, identity: tuple) -> dict:
		platform, self_id = identity
		return {
			"Authorization": f"Bearer {self.settings.token}",
			"Satori-Platform": platform,
			"Satori-User-ID": self_id,
			"Content-Type": "application/json",
		}

	def _recv_loop(self) -> None:
		backoff = max(0.5, float(self.settings.reconnect_min_seconds or 1.0))
		max_backoff = max(backoff, float(self.settings.reconnect_max_seconds or 30.0))
		try:
			max_attempts = int(self.settings.max_reconnect_times)
		except (TypeError, ValueError):
			max_attempts = 10
		failures = 0
		while not self._stop.is_set():
			error: Optional[Exception] = None
			try:
				self._connect_once()
			except Exception as e:
				error = e
			had_session = self.connected
			self.connected = False
			self.logins = []
			self._apply_login()
			if self._stop.is_set():
				break
			if error is not None:
				reason = str(error) if isinstance(error, SatoriError) else type(error).__name__
				self.logger.warning(f"Satori 连接断开/异常: {reason}")
			if had_session:
				failures = 0
				backoff = max(0.5, float(self.settings.reconnect_min_seconds or 1.0))
			else:
				failures += 1
				if max_attempts > 0 and failures >= max_attempts:
					self.reconnect_exhausted = True
					self.logger.error(
						f"连续重连失败已达上限 {max_attempts} 次，已停止重连；"
						f"请检查 Satori 服务端或令牌，重启插件（!!MCDR reload plugin）后才会再次尝试"
					)
					break
				limit = max_attempts if max_attempts > 0 else "∞"
				self._detail(f"第 {failures}/{limit} 次重连尝试")
			if self._stop.wait(backoff):
				break
			backoff = min(backoff * 2.0, max_backoff)

	def _connect_once(self) -> None:
		header = [f"Authorization: Bearer {self.settings.token}"]
		self._detail("正在连接 Satori")
		ws = websocket.create_connection(
			self.ws_url, header=header, timeout=15,
			enable_multithread=True, suppress_origin=True,
		)
		self._ws = ws
		try:
			if self._stop.is_set():
				return
			ws.send(json.dumps({"op": 3, "body": {"token": self.settings.token}}))
			self._receive_frames(ws)
		finally:
			self._ws = None
			ws.close()

	def _receive_frames(self, ws) -> None:
		# Satori uses application frames. WebSocket control pings alone do not count.
		started = last_pong = time.monotonic()
		next_ping = started + _PING_INTERVAL
		while not self._stop.is_set():
			now = time.monotonic()
			if now - (last_pong if self.connected else started) >= _HEARTBEAT_TIMEOUT:
				raise SatoriError("Satori READY/PONG 超时")
			if now >= next_ping:
				ws.settimeout(_PING_INTERVAL)
				ws.send(json.dumps({"op": 1}))
				next_ping = now + _PING_INTERVAL
			ws.settimeout(max(0.01, next_ping - now))
			try:
				raw = ws.recv()
			except websocket.WebSocketTimeoutException:
				continue
			if not raw:
				raise SatoriError("WebSocket 连接被关闭")
			try:
				data = json.loads(raw)
			except (ValueError, TypeError):
				continue
			if not isinstance(data, dict) or self._stop.is_set():
				continue
			if data.get("op") in (2, 4):
				last_pong = time.monotonic()
			self._dispatch_frame(ws, data)

	def _update_login(self, kind: str, login: dict) -> None:
		identity = self._login_identity(login)
		if not all(identity):
			return
		for index, entry in enumerate(self.logins):
			if self._login_identity(entry) == identity:
				if kind == "login-removed":
					self.logins.pop(index)
				else:
					self.logins[index] = login
				break
		else:
			if kind != "login-removed":
				self.logins.append(login)
		self._apply_login()

	def _dispatch_frame(self, ws, data: dict) -> None:
		op = data.get("op")
		body = data.get("body")
		if op == 4 and isinstance(body, dict):  # READY
			logins = body.get("logins")
			if not isinstance(logins, list):
				return
			self.logins = [login for login in logins if isinstance(login, dict)]
			self._apply_login()
			self.connected = True
			self.logger.info(f"Satori 已就绪，登录账号数: {len(self.logins)}")
		elif op == 0:  # EVENT
			if isinstance(body, dict):
				kind = body.get("type")
				login = body.get("login")
				if kind in ("login-added", "login-updated", "login-removed") and isinstance(login, dict):
					self._update_login(kind, login)
				try:
					self.on_event(body)
				except Exception as e:
					self.logger.warning(f"处理 Satori 事件出错: {type(e).__name__}")
		elif op == 1:  # PING -> PONG
			sn = (body or {}).get("sn") if isinstance(body, dict) else None
			try:
				ws.send(json.dumps({"op": 2, "body": {"sn": sn}}))
			except Exception:
				pass

	def send_message(self, channel_id, content: str) -> bool:
		identity = self._identity
		if self._stop.is_set() or not content or not channel_id or not all(identity):
			return False
		try:
			self._out_queue.put_nowait((identity, str(channel_id), str(content)))
		except queue.Full:
			self.logger.warning("Satori 发送队列已满，已拒绝新消息")
			return False
		return True

	def _send_loop(self) -> None:
		while not self._stop.is_set():
			item = self._out_queue.get()
			if item is None or self._stop.is_set():
				break
			identity, channel_id, text = item
			try:
				self._post_message(channel_id, text, identity)
			except Exception as e:
				reason = str(e) if isinstance(e, SatoriError) else type(e).__name__
				self.logger.warning(f"发送消息到 {channel_id} 失败: {reason}")

	def _post_message(self, channel_id: str, text: str, identity: tuple) -> None:
		if identity != self._identity:
			raise SatoriError("登录账号已变更")
		session = self._get_session()
		if session is None:
			raise SatoriError("Palladium 客户端已停止")
		resp = session.post(
			f"{self.http_base}/v1/message.create",
			headers=self._session_headers(identity),
			json={"channel_id": str(channel_id), "content": escape_satori_text(text)},
			timeout=10,
		)
		if not 200 <= resp.status_code < 300:
			raise SatoriError(f"HTTP {resp.status_code}")

	def _cache_fresh(self, gid: str) -> bool:
		return gid in self._channel_name_cache and time.monotonic() - self._channel_name_ts[gid] < _CHANNEL_TTL

	def fetch_channel_name(self, channel_id) -> Optional[str]:
		gid = str(channel_id)
		with self._channel_name_lock:
			if self._cache_fresh(gid):
				return self._channel_name_cache[gid]
			identity = self._identity
		session = self._get_session()
		if session is None or not all(identity) or self._stop.is_set():
			return None
		result = None
		try:
			resp = session.post(
				f"{self.http_base}/v1/channel.get",
				headers=self._session_headers(identity), json={"channel_id": gid}, timeout=6,
			)
			if 200 <= resp.status_code < 300:
				data = resp.json()
				if isinstance(data, dict) and data.get("name"):
					result = str(data["name"])
		except (requests.RequestException, ValueError) as e:
			self._detail(f"查询群名失败: {type(e).__name__}")
		with self._channel_name_lock:
			if self._stop.is_set():
				return None
			# The result belongs to the original caller, even if WS reconnected meanwhile.
			if identity == self._identity:
				self._channel_name_cache[gid] = result
				self._channel_name_ts[gid] = time.monotonic()
		return result

	def _prefetch(self, gid: str) -> None:
		try:
			self.fetch_channel_name(gid)
		finally:
			with self._channel_name_lock:
				self._pending_lookups.discard(gid)

	def prefetch_channel_name(self, channel_id) -> Optional[str]:
		"""命中缓存时直接返回；过期或未命中时异步查询，每个频道最多一个在途请求。"""
		gid = str(channel_id)
		with self._channel_name_lock:
			if self._cache_fresh(gid):
				return self._channel_name_cache[gid]
			pool = self._channel_pool
			if pool is not None and gid not in self._pending_lookups and all(self._identity):
				self._pending_lookups.add(gid)
				pool.submit(self._prefetch, gid)
		return None
