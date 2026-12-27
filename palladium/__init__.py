"""Palladium（钯）—— MCDReforged Satori 连接 API 插件。

本插件只做传输层：连接 Satori 服务端、收发消息、管理重连并提供公开 API。
业务插件（如 Platinum）通过 ``server.get_plugin_instance("palladium")`` 调用。
"""

from typing import Optional

from mcdreforged.api.all import PluginServerInterface

from .api import PalladiumAPI
from .config import load_config, log_detail
from .satori import SatoriClient

_api: Optional[PalladiumAPI] = None
_client: Optional[SatoriClient] = None
_debug: bool = False


def get_api() -> Optional[PalladiumAPI]:
	"""获取当前插件实例暴露的 API（供同进程内调用；跨插件请用 get_plugin_instance）。"""
	return _api


def _require_api() -> PalladiumAPI:
	if _api is None:
		raise RuntimeError("Palladium API 尚未就绪（插件未加载或加载失败）")
	return _api


# 顶层转发：server.get_plugin_instance("palladium") 返回的是本模块，业务插件可直接在模块上调用 API。
# 注意模块不支持 @property 描述符，状态一律提供 getter 函数；对象式 API 请用 get_api()。
def get_connected() -> bool:
	return _require_api().connected


def get_platform():
	return _require_api().platform


def get_self_id():
	return _require_api().self_id


def get_logins():
	return _require_api().logins


def get_available() -> bool:
	return _api is not None and _api.available


def send_message(channel_id, content) -> bool:
	return _require_api().send_message(channel_id, content)


def fetch_channel_name(channel_id):
	return _require_api().fetch_channel_name(channel_id)


def prefetch_channel_name(channel_id) -> Optional[str]:
	return _require_api().prefetch_channel_name(channel_id)


def add_listener(callback) -> None:
	_require_api().add_listener(callback)


def remove_listener(callback) -> None:
	_require_api().remove_listener(callback)


def on_load(server: PluginServerInterface, prev_module) -> None:
	global _api, _client, _debug
	server.logger.debug("正在加载 钯 ...")

	settings, enabled, debug = load_config(server)
	_debug = debug
	if not enabled:
		server.logger.info("连接已禁用，仅提供 API")
		_api = PalladiumAPI(None, server.logger)
		log_detail(server.logger, debug, "钯 已加载（仅 API）")
		return

	api = PalladiumAPI(None, server.logger)
	client = SatoriClient(settings, api._dispatch, server.logger, debug=debug)
	api._client = client
	_api = api
	_client = client
	try:
		client.start()
	except Exception as e:
		client.stop()
		api._client = None
		_client = None
		server.logger.error(f"启动 Satori 客户端失败: {e}")
	log_detail(server.logger, debug, "钯 已加载，API 可通过 get_plugin_instance('palladium') 获取")


def on_unload(server: PluginServerInterface) -> None:
	global _api, _client, _debug
	if _client is not None:
		try:
			_client.stop()
		except Exception as e:
			server.logger.warning(f"停止 Satori 客户端失败: {type(e).__name__}")
	if _api is not None:
		_api._client = None
	_client = None
	_api = None
	log_detail(server.logger, _debug, "钯 已卸载")
	_debug = False
