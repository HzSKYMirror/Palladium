"""Palladium（钯）—— MCDReforged Satori 连接 API 插件。

本插件只做传输层：连接 Satori 服务端、收发消息、管理重连并提供公开 API。
业务插件（如 Platinum）通过 ``server.get_plugin_instance("palladium")`` 调用。
"""

from typing import Optional

from mcdreforged.api.all import PluginServerInterface

from .api import PalladiumAPI
from .config import load_config
from .satori import SatoriClient

_api: Optional[PalladiumAPI] = None
_client: Optional[SatoriClient] = None


def get_api() -> Optional[PalladiumAPI]:
	"""获取当前插件实例暴露的 API（供同进程内调用；跨插件请用 get_plugin_instance）。"""
	return _api


def on_load(server: PluginServerInterface, prev_module) -> None:
	global _api, _client
	server.logger.info("[Palladium] 正在加载 钯 ...")

	settings, enabled = load_config(server)
	if not enabled:
		server.logger.info("[Palladium] enabled=false，仅提供 API，不连接 Satori")
		_api = PalladiumAPI(None, server.logger)
		return

	api = PalladiumAPI(None, server.logger)
	client = SatoriClient(settings, api._dispatch, server.logger)
	api._client = client
	_api = api
	_client = client
	try:
		client.start()
	except Exception as e:
		server.logger.error(f"[Palladium] 启动 Satori 客户端失败: {e}")
	server.logger.info("[Palladium] 钯 已加载，API 可通过 get_plugin_instance('palladium') 获取")


def on_unload(server: PluginServerInterface) -> None:
	global _api, _client
	if _client is not None:
		try:
			_client.stop()
		except Exception:
			pass
	_client = None
	_api = None
	server.logger.info("[Palladium] 钯 已卸载")
