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


def test_config_does_not_enable_on_error():
    from tempfile import TemporaryDirectory
    from pathlib import Path
    from unittest.mock import Mock

    with TemporaryDirectory() as folder:
        server = Mock()
        server.get_data_folder.return_value = folder
        path = Path(folder, "config.yml")
        path.write_text("enabled: false\nsatori:\n  self_id: 123\n", encoding="utf-8")
        settings, enabled, debug = load_config(server)
        assert not enabled and settings.self_id == "123"
        for invalid in ("enabled: false\nsatori: [", "enabled: 'false'\n", "[]\n"):
            path.write_text(invalid, encoding="utf-8")
            assert load_config(server)[1] is False
            assert path.read_text(encoding="utf-8") == invalid


def test_login_selection_and_queue():
    import queue
    from unittest.mock import Mock
    from palladium.config import SatoriSettings

    settings = SatoriSettings.deserialize({"platform": "qq"})
    client = SatoriClient(settings, Mock(), Mock())
    api = PalladiumAPI(client, Mock())
    first = {"platform": "other", "user": {"id": "1"}}
    second = {"platform": "qq", "user": {"id": "2"}}
    client._dispatch_frame(None, {"op": 4, "body": {"logins": [None, first, second]}})
    assert (api.platform, api.self_id) == ("qq", "2")
    client._out_queue = queue.Queue(maxsize=1)
    assert api.send_message("G", "hello") and not api.send_message("G", "full")
    for kind, expected in [("login-removed", None), ("login-added", "2")]:
        client._dispatch_frame(None, {"op": 0, "body": {"type": kind, "login": second}})
        assert api.self_id == expected
    client._dispatch_frame(None, {"op": 4, "body": {"logins": []}})
    assert api.self_id is None and not api.send_message("G", "offline")
    client.stop()
    assert not api.connected


def test_heartbeat_and_close():
    import json
    from unittest.mock import Mock, patch
    from palladium.config import SatoriSettings
    from palladium.satori import SatoriError

    ws = Mock()
    ws.recv.side_effect = ['{"op":4,"body":{"logins":[]}}', '[]', '{"op":2}', '{}']
    client = SatoriClient(SatoriSettings(), Mock(), Mock())
    with patch("palladium.satori.websocket.create_connection", return_value=ws), \
            patch("palladium.satori.time.monotonic", side_effect=[0, 0, 0, 10, 11, 11, 21, 42]):
        try:
            client._connect_once()
        except SatoriError:
            pass
        else:
            raise AssertionError("missing heartbeat timeout")
    assert [json.loads(call[0][0])["op"] for call in ws.send.call_args_list] == [3, 1, 1]
    ws.close.assert_called_once()
    assert client._ws is None


def test_channel_refresh_and_shutdown():
    from unittest.mock import Mock
    from palladium.config import SatoriSettings

    settings = SatoriSettings.deserialize({"platform": "qq", "self_id": "bot"})
    client = SatoriClient(settings, Mock(), Mock())
    session = client._session = Mock()
    session.post.return_value.status_code = 200
    session.post.return_value.json.return_value = {"name": "updated"}
    pool = client._channel_pool = Mock()
    client._channel_name_cache["G"] = None
    client._channel_name_ts["G"] = time.monotonic() - 31
    client.prefetch_channel_name("G")
    client.prefetch_channel_name("G")
    pool.submit.assert_called_once()
    fn, gid = pool.submit.call_args[0]
    fn(gid)
    assert client.prefetch_channel_name("G") == "updated"
    assert client.fetch_channel_name("G") == "updated"
    session.post.assert_called_once()
    client.stop()
    session.close.assert_called_once()
    assert not PalladiumAPI(client, Mock()).send_message("G", "late")


def test_start_failure_disables_transport():
    from unittest.mock import Mock, patch
    from palladium.config import SatoriSettings

    server = Mock()
    with patch("palladium.load_config", return_value=(SatoriSettings(), True, False)), \
            patch("palladium.SatoriClient.start", side_effect=RuntimeError):
        palladium.on_load(server, None)
        assert not palladium.get_available()
        palladium.on_unload(server)


def test_lookup_during_login_change():
    from unittest.mock import Mock
    from palladium.config import SatoriSettings

    client = SatoriClient(SatoriSettings(), Mock(), Mock())
    login = {"platform": "test", "user": {"id": "one"}}
    client._dispatch_frame(None, {"op": 4, "body": {"logins": [login]}})

    def switch_login(*args, **kwargs):
        client._dispatch_frame(None, {"op": 4, "body": {"logins": []}})
        response = Mock(status_code=200)
        response.json.return_value = {"name": "first group"}
        return response

    client._session = Mock()
    client._session.post.side_effect = switch_login
    assert client.fetch_channel_name("G") == "first group"
    assert client.fetch_channel_name("G") is None
    client.stop()


if __name__ == "__main__":
    test_lookup_during_login_change()
    test_config_does_not_enable_on_error()
    test_login_selection_and_queue()
    test_heartbeat_and_close()
    test_channel_refresh_and_shutdown()
    test_start_failure_disables_transport()
    test_escape()
    test_default_yaml()
    test_load_config_scalar_float()
    test_api_listeners()
    test_module_level_api_forwarding()
    test_channel_name_cache_and_escaping()
    print("all pure tests passed")
