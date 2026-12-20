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
		self._out_queue: "queue.Queue" = queue.Queue()
		self._ws = None
		self._session: Optional[requests.Session] = None
		self._session_lock = threading.Lock()
		self._headers_cache: Optional[dict] = None
		self._headers_key: Optional[tuple] = None
		self._base_cache: Optional[str] = None
		self._base_key: Optional[tuple] = None
		self._channel_name_cache: dict = {}
		self._channel_name_ts: dict = {}
		self._channel_name_lock = threading.RLock()
		self._channel_pool: Optional[ThreadPoolExecutor] = None
		self.connected = False
		self.logins: List[dict] = []
		self._platform: Optional[str] = None
		self._self_id: Optional[str] = None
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
		return self._platform or (self.settings.platform or None)

	@property
	def self_id(self) -> Optional[str]:
		if self._self_id:
			return self._self_id
		return str(self.settings.self_id) if self.settings.self_id else None

	def _apply_login(self) -> None:
		if self.settings.platform and self.settings.self_id:
			self._platform = str(self.settings.platform)
			self._self_id = str(self.settings.self_id)
			return
		if self.logins:
			first = self.logins[0]
			platform = first.get("platform")
			user = first.get("user") or {}
			uid = user.get("id")
			if platform:
				self._platform = str(platform)
			if uid is not None:
				self._self_id = str(uid)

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
		try:
			if self._ws is not None:
				self._ws.close()
		except Exception:
			pass
		self._out_queue.put(None)
		if self._channel_pool is not None:
			self._channel_pool.shutdown(wait=False, cancel_futures=True)
			self._channel_pool = None

	def _get_session(self) -> Optional[requests.Session]:
		with self._session_lock:
			return self._session

	def _session_headers(self) -> dict:
		platform = str(self.platform)
		self_id = str(self.self_id)
		key = (self.settings.token, platform, self_id)
		if self._headers_key != key or self._headers_cache is None:
			self._headers_cache = {
				"Authorization": f"Bearer {self.settings.token}",
				"Satori-Platform": platform,
				"Satori-User-ID": self_id,
				"Content-Type": "application/json",
			}
			self._headers_key = key
		return self._headers_cache

	def _cached_base(self) -> str:
		key = (self.settings.host, self.settings.port, self.settings.secure)
		if self._base_key != key or self._base_cache is None:
			self._base_cache = self.http_base
			self._base_key = key
		return self._base_cache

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
			if self._stop.is_set():
				break
			if error is not None:
				self.logger.warning(f"Satori 连接断开/异常: {error}")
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
		self.logger.info(f"正在连接 Satori: {self.ws_url}")
		ws = websocket.create_connection(
			self.ws_url, header=header, timeout=15,
			enable_multithread=True, suppress_origin=True,
		)
		self._ws = ws
		ws.send(json.dumps({"op": 3, "body": {"token": self.settings.token}}))
		ws.settimeout(30.0)
		while not self._stop.is_set():
			try:
				raw = ws.recv()
			except websocket.WebSocketTimeoutException:
				try:
					ws.ping()
				except Exception as e:
					raise SatoriError(f"keepalive ping failed: {e}")
				continue
			except Exception as e:
				raise SatoriError(str(e))
			if raw is None or raw == "" or raw == b"":
				raise SatoriError("WebSocket 连接被关闭")
			try:
				data = json.loads(raw)
			except (ValueError, TypeError):
				continue
			self._dispatch_frame(ws, data)
		try:
			ws.close()
		except Exception:
			pass

	def _dispatch_frame(self, ws, data: dict) -> None:
		op = data.get("op")
		body = data.get("body")
		if op == 4:  # READY
			self.logins = list((body or {}).get("logins") or [])
			self._apply_login()
			self.connected = True
			ids = ", ".join(
				f"{(l.get('platform') if isinstance(l, dict) else '?')}:"
				f"{(((l.get('user') or {}).get('id')) if isinstance(l, dict) else '?')}"
				for l in self.logins
			)
			self.logger.info(f"Satori 已就绪，登录账号: {ids or '(无)'}")
		elif op == 0:  # EVENT
			if isinstance(body, dict):
				try:
					self.on_event(body)
				except Exception as e:
					self.logger.warning(f"处理 Satori 事件出错: {e}")
		elif op == 1:  # PING -> PONG
			sn = (body or {}).get("sn") if isinstance(body, dict) else None
			try:
				ws.send(json.dumps({"op": 2, "body": {"sn": sn}}))
			except Exception:
				pass

	def send_message(self, channel_id, content: str) -> None:
		if not content:
			return
		self._out_queue.put((str(channel_id), str(content)))

	def _send_loop(self) -> None:
		while not self._stop.is_set():
			item = self._out_queue.get()
			if item is None:
				break
			channel_id, text = item
			try:
				self._post_message(channel_id, text)
			except Exception as e:
				self.logger.warning(f"发送消息到 {channel_id} 失败: {e}")

	def _post_message(self, channel_id: str, text: str) -> None:
		self._apply_login()
		if not self.platform or not self.self_id:
			raise SatoriError("尚未确定 platform/self_id，无法发送消息")
		session = self._get_session()
		if session is None:
			raise SatoriError("Palladium 客户端已停止")
		resp = session.post(
			f"{self._cached_base()}/v1/message.create",
			headers=self._session_headers(),
			json={"channel_id": str(channel_id), "content": escape_satori_text(text)},
			timeout=10,
		)
		if resp.status_code >= 400:
			raise SatoriError(f"HTTP {resp.status_code}: {resp.text[:200]}")

	def fetch_channel_name(self, channel_id) -> Optional[str]:
		gid = str(channel_id)
		with self._channel_name_lock:
			if gid in self._channel_name_cache:
				if time.monotonic() - self._channel_name_ts.get(gid, 0) < 30.0:
					return self._channel_name_cache[gid]
		self._apply_login()
		if not self.platform or not self.self_id:
			return None
		session = self._get_session()
		if session is None:
			return None
		try:
			resp = session.post(
				f"{self._cached_base()}/v1/channel.get",
				headers=self._session_headers(), json={"channel_id": gid}, timeout=6,
			)
			if resp.status_code < 400:
				data = resp.json()
				if isinstance(data, dict):
					name = data.get("name")
					result = str(name) if name else None
					with self._channel_name_lock:
						self._channel_name_cache[gid] = result
						self._channel_name_ts[gid] = time.monotonic()
					return result
		except Exception:
			pass
		with self._channel_name_lock:
			self._channel_name_cache[gid] = None
			self._channel_name_ts[gid] = time.monotonic()
		return None

	def prefetch_channel_name(self, channel_id) -> None:
		"""异步预热群名缓存：从线程池查询，避免阻塞 WS 接收线程。"""
		gid = str(channel_id)
		with self._channel_name_lock:
			if gid in self._channel_name_cache:
				return
			pool = self._channel_pool
		if pool is not None:
			pool.submit(self.fetch_channel_name, gid)
