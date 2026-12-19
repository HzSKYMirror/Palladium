"""纯逻辑测试：python3 tests/test_pure.py"""

import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from io import StringIO
from ruamel.yaml import YAML

from palladium.satori import escape_satori_text
from palladium.api import PalladiumAPI
from palladium.config import build_default_yaml
import palladium


def test_escape():
    assert escape_satori_text("<Bingo-Alice> hi & <3") == "&lt;Bingo-Alice&gt; hi &amp; &lt;3"
    assert escape_satori_text("") == ""
    assert escape_satori_text("中文 🟢 不受影响") == "中文 🟢 不受影响"


def test_default_yaml():
    data = YAML(typ="safe").load(StringIO(build_default_yaml()))
    assert data["satori"]["host"] == "127.0.0.1"
    assert data["satori"]["port"] == 5600
    assert data["satori"]["token"] == ""
    assert data["satori"]["max_reconnect_times"] == 10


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


if __name__ == "__main__":
    test_escape()
    test_default_yaml()
    test_api_listeners()
    test_module_level_api_forwarding()
    print("all pure tests passed")
