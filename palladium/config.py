"""Palladium（钯）配置：Satori 连接参数。

通过 ``server.get_plugin_instance("palladium").config`` 读取。
首次加载在 data 目录生成带注释 config.yml；之后读取并补齐缺省字段。
"""

import os
from io import StringIO
from pathlib import Path
from typing import Any

from mcdreforged.api.all import PluginServerInterface, Serializable

try:
	from ruamel.yaml import YAML
except ImportError:  # pragma: no cover
	YAML = None  # type: ignore


CONFIG_FILE_NAME = "config.yml"
TOKEN_ENV_VAR = "PALLADIUM_SATORI_TOKEN"


class SatoriSettings(Serializable):
	host: str = "127.0.0.1"
	port: int = 5600
	token: str = ""
	platform: str = ""
	self_id: str = ""
	secure: bool = False
	reconnect_min_seconds: float = 1.0
	reconnect_max_seconds: float = 30.0
	max_reconnect_times: int = 10


_DEFAULT_YAML_TEMPLATE = """# Palladium（钯）配置文件 —— Satori 连接 API
# 本插件只负责连接 Satori 服务端并提供收发消息 API，不处理业务逻辑。
# 修改后执行: !!MCDR reload plugin  生效

enabled: true
debug: false          # 调试：输出配置、重连等详细日志

# ===== Satori 连接 =====
satori:
  host: "127.0.0.1"
  port: 5600
  # 访问令牌（Authorization: Bearer <token>）；留空则回退环境变量 PALLADIUM_SATORI_TOKEN
  token: ""
  # 机器人所在平台与自身 ID；留空则自动使用 READY 返回的第一个登录账号
  platform: ""
  self_id: ""
  # 是否使用 https / wss（局域网测试一般为 false）
  secure: false
  reconnect_min_seconds: 1.0
  reconnect_max_seconds: 30.0
  # 最大连续重连次数；超过后停止重连，需重启插件才会再次尝试（<=0 表示无限）
  max_reconnect_times: 10
"""


def build_default_yaml() -> str:
	return _DEFAULT_YAML_TEMPLATE


def config_file_path(server: PluginServerInterface) -> Path:
	return Path(server.get_data_folder()) / CONFIG_FILE_NAME


def resolve_token(token: str) -> str:
	value = (token or "").strip()
	if value:
		return value
	return (os.environ.get(TOKEN_ENV_VAR) or "").strip()


def _to_plain(value: Any) -> Any:
	"""Convert ruamel scalar/mapping subclasses to built-in Python types."""
	if isinstance(value, dict):
		return {_to_plain(k): _to_plain(v) for k, v in value.items()}
	if isinstance(value, list):
		return [_to_plain(v) for v in value]
	if isinstance(value, bool):
		return bool(value)
	if isinstance(value, int):
		return int(value)
	if isinstance(value, float):
		return float(value)
	if isinstance(value, str):
		return str(value)
	return value


def log_detail(logger, debug: bool, message: str) -> None:
	"""详细日志：debug=true 时输出到 INFO，否则仅输出到 DEBUG。"""
	if debug:
		logger.info(message)
	else:
		logger.debug(message)


def load_config(server: PluginServerInterface):
	"""读取 config.yml，缺失则生成默认；缺省字段补齐并写回。返回 (设置, enabled, debug)。"""
	path = config_file_path(server)
	if not path.is_file():
		try:
			path.parent.mkdir(parents=True, exist_ok=True)
			path.write_text(build_default_yaml(), encoding="utf-8")
			server.logger.info(f"已生成默认配置: {path}")
		except Exception as e:
			server.logger.error(f"写入默认配置失败 {path}: {e}")

	if YAML is not None:
		try:
			root = YAML(typ="rt").load(StringIO(path.read_text(encoding="utf-8")))
			if not isinstance(root, dict):
				raise ValueError("配置根节点应为映射")
			ref = SatoriSettings().serialize()
			ref["token"] = ""
			changed = False
			if "enabled" not in root:
				root["enabled"] = True
				changed = True
			if "debug" not in root:
				if "enabled" in root and hasattr(root, "insert"):
					keys = list(root.keys())
					root.insert(keys.index("enabled") + 1, "debug", False)
				else:
					root["debug"] = False
				changed = True
			s = root.setdefault("satori", {})
			if not isinstance(s, dict):
				raise ValueError("satori 应为映射")
			for k, v in ref.items():
				if k not in s:
					s[k] = v
					changed = True
			enabled, debug = root["enabled"], root["debug"]
			if not isinstance(enabled, bool) or not isinstance(debug, bool):
				raise ValueError("enabled 和 debug 应为布尔值")
			satori_data = _to_plain(s)
			if type(satori_data["self_id"]) is int:
				satori_data["self_id"] = str(satori_data["self_id"])
			satori_data["token"] = resolve_token(str(satori_data.get("token") or ""))
			settings = SatoriSettings.deserialize(satori_data)
			if changed:
				buf = StringIO()
				YAML(typ="rt").dump(root, buf)
				path.write_text(buf.getvalue(), encoding="utf-8")
				log_detail(server.logger, debug, f"已补齐配置字段: {path}")
			log_detail(server.logger, debug, f"配置已加载: {path}")
			return settings, enabled, debug
		except Exception as e:
			# YAML 异常可能含有原文片段。解析失败时也不能向默认地址发起连接。
			server.logger.error(f"读取配置失败 {path} ({type(e).__name__})，已禁用连接")
	else:
		server.logger.error("缺少 ruamel.yaml，已禁用连接")
	return SatoriSettings(), False, False
