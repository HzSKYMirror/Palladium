"""纯逻辑测试：python3 tests/test_pure.py"""

import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from io import StringIO
from ruamel.yaml import YAML

from palladium.satori import escape_satori_text
from palladium.satori import SatoriClient
from palladium.api import PalladiumAPI
from palladium.config import build_default_yaml, load_config
import palladium
import time


def test_escape():
    assert escape_satori_text("<Bingo-Alice> hi & <3") == "&lt;Bingo-Alice&gt; hi &amp; &lt;3"
    assert escape_satori_text("") == ""
    assert escape_satori_text("中文 🟢 不受影响") == "中文 🟢 不受影响"


def test_default_yaml():
    data = YAML(typ="safe").load(StringIO(build_default_yaml()))
    assert data["debug"] is False
    assert data["satori"]["host"] == "127.0.0.1"
    assert data["satori"]["port"] == 5600
    assert data["satori"]["token"] == ""
    assert data["satori"]["max_reconnect_times"] == 10


def test_load_config_scalar_float():
    import tempfile
    from pathlib import Path

    class FakeLogger:
        def debug(self, *a):
            pass
        def info(self, *a):
            pass
        def warning(self, *a):
            pass
        def error(self, *a):
            pass

    class FakeServer:
        def __init__(self, folder):
            self.folder = folder
            self.logger = FakeLogger()
        def get_data_folder(self):
            return self.folder

    with tempfile.TemporaryDirectory() as folder:
        Path(folder, "config.yml").write_text(
            "enabled: true\n"
            "debug: true\n"
            "satori:\n"
            "  host: \"satori.example.com\"\n"
            "  port: 443\n"
            "  token: \"test-token\"\n"
            "  secure: true\n"
            "  reconnect_min_seconds: 1.5\n"
            "  reconnect_max_seconds: 30.0\n"
            "  max_reconnect_times: 10\n",
            encoding="utf-8",
        )
        settings, enabled, debug = load_config(FakeServer(folder))
        assert enabled is True
        assert debug is True
        assert settings.host == "satori.example.com"
        assert settings.port == 443
        assert settings.token == "test-token"
        assert settings.secure is True
        assert settings.reconnect_min_seconds == 1.5
        assert settings.reconnect_max_seconds == 30.0
        assert settings.max_reconnect_times == 10


def test_api_listeners():
    class FakeLogger:
        def warning(self, *a):
            pass

    api = PalladiumAPI(None, FakeLogger())
    got = []
    def cb(event):
        got.append(event)
    api.add_listener(cb)
    api.add_listener(cb)
    api._dispatch({"type": "x"})
    assert got == [{"type": "x"}]
    api.remove_listener(cb)
    api._dispatch({"type": "y"})
    assert got == [{"type": "x"}]
    assert api.connected is False and api.send_message("g", "x") is False


def test_module_level_api_forwarding():
    class FakeLogger:
        def warning(self, *a):
            pass
    api = PalladiumAPI(None, FakeLogger())
    palladium._api = api
    palladium._client = None
    assert palladium.get_api() is api
    assert palladium.get_connected() is False
    assert palladium.get_available() is False
    assert palladium.send_message("g", "x") is False
    called = []
    palladium.add_listener(lambda e: called.append(e))
    api._dispatch({"type": "t"})
    assert called == [{"type": "t"}]
    palladium._api = None


def test_channel_name_cache_and_escaping():
    class FakeLogger:
        def warning(self, *a):
            pass
    class FakeSettings:
        host = "127.0.0.1"
        port = 5600
        secure = False
        token = "t"
        platform = "qq"
        self_id = "bot"
        reconnect_min_seconds = 1
        reconnect_max_seconds = 2
        max_reconnect_times = 1

    client = SatoriClient(FakeSettings(), lambda e: None, FakeLogger())
    client._channel_name_cache["CACHE"] = "云镜之端"
    client._channel_name_ts["CACHE"] = time.monotonic()
    assert client.fetch_channel_name("CACHE") == "云镜之端"


if __name__ == "__main__":
    test_escape()
    test_default_yaml()
    test_load_config_scalar_float()
    test_api_listeners()
    test_module_level_api_forwarding()
    test_channel_name_cache_and_escaping()
    print("all pure tests passed")
