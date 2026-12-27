"""Palladium 对外 API。

其它插件通过 ``server.get_plugin_instance("palladium")`` 获取本插件实例，
直接调用下列属性/方法：

- ``connected`` / ``platform`` / ``self_id`` / ``logins``：连接状态与登录身份
- ``send_message(channel_id, content)``：异步发送一条群消息（自动 XML 转义）
- ``fetch_channel_name(channel_id)``：查询群名，失败返回 None
- ``add_listener(callback)`` / ``remove_listener(callback)``：订阅/退订 Satori 事件

回调签名 ``callback(event: dict)``，收到的是 Satori op:0 EVENT 的原始 body
（如 ``{"type": "message-created", "message": {...}, ...}``）。
回调在 Palladium 的 WS 接收线程中被调用，请勿在回调里做耗时操作。
"""

import threading
from typing import Callable, List, Optional

from .satori import SatoriClient


class PalladiumAPI:
	def __init__(self, client: Optional[SatoriClient], logger):
		self._client = client
		self.logger = logger
		self._listeners: List[Callable[[dict], None]] = []
		self._lock = threading.RLock()

	# ---- 连接状态 ----
	@property
	def connected(self) -> bool:
		return bool(self._client and self._client.connected)

	@property
	def platform(self) -> Optional[str]:
		return self._client.platform if self._client else None

	@property
	def self_id(self) -> Optional[str]:
		return self._client.self_id if self._client else None

	@property
	def logins(self) -> List[dict]:
		return list(self._client.logins) if self._client else []

	@property
	def available(self) -> bool:
		"""Palladium 自身是否已启用并创建底层客户端（即使还没 READY）。"""
		return self._client is not None

	# ---- 订阅 ----
	def add_listener(self, callback: Callable[[dict], None]) -> None:
		with self._lock:
			if callback not in self._listeners:
				self._listeners.append(callback)

	def remove_listener(self, callback: Callable[[dict], None]) -> None:
		with self._lock:
			if callback in self._listeners:
				self._listeners.remove(callback)

	def _dispatch(self, event: dict) -> None:
		with self._lock:
			listeners = list(self._listeners)
		for cb in listeners:
			try:
				cb(event)
			except Exception as e:
				self.logger.warning(f"事件监听器 {getattr(cb, '__name__', type(cb).__name__)} 出错: {type(e).__name__}")

	# ---- 发送 / 查询 ----
	def send_message(self, channel_id, content) -> bool:
		"""返回消息是否成功入队。"""
		return bool(self._client and self._client.send_message(channel_id, content))

	def fetch_channel_name(self, channel_id) -> Optional[str]:
		if not self._client:
			return None
		return self._client.fetch_channel_name(channel_id)

	def prefetch_channel_name(self, channel_id) -> Optional[str]:
		"""有缓存则返回群名，否则异步预热。"""
		if self._client:
			return self._client.prefetch_channel_name(channel_id)
		return None
