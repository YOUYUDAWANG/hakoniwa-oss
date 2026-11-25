"""Failed sensing must not advance the collector's healthy heartbeat."""
import errno
import importlib.util
from pathlib import Path

import pytest


def collector(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("collector_health", Path(__file__).parents[1] / "deploy/mac/alife-collector.py")
    col = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(col)
    monkeypatch.setattr(col, "STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(col, "LOG", str(tmp_path / "log"))
    monkeypatch.setattr(col, "load_state", lambda _: {"files": {"old.md": {}}, "photos": {"pk": 1}, "heartbeat": 0, "activitywatch": {"last_hour_end": 1}})
    monkeypatch.setattr(col, "save_state", lambda *args: None)
    monkeypatch.setattr(col, "keychain", lambda: "test")
    sent = []
    monkeypatch.setattr(col, "post", lambda server, key, events: sent.extend(events) or {"events": []})
    return col, sent


@pytest.mark.parametrize("part", ["vault", "photos"])
@pytest.mark.parametrize("error", [PermissionError("denied"), OSError(errno.EPERM, "denied")])
def test_permission_failure_withholds_heartbeat(monkeypatch, tmp_path, part, error):
    col, sent = collector(monkeypatch, tmp_path)
    def denied(*args, **kwargs):
        raise error
    monkeypatch.setattr(col, "changes" if part == "vault" else "photo_items", denied)
    monkeypatch.setattr("sys.argv", ["c", "--" + part, str(tmp_path), "--no-aw"])
    assert col.main() == 1
    assert not any(e["kind"] == "heartbeat" for e in sent)


def test_failed_split_does_not_get_healthy_heartbeat_from_aw(monkeypatch, tmp_path):
    col, sent = collector(monkeypatch, tmp_path)
    monkeypatch.setattr(col, "run_split", lambda _: 3)
    monkeypatch.setattr(col, "collect_activitywatch", lambda **kwargs: ([], {"last_hour_end": 2}))
    monkeypatch.setattr("sys.argv", ["c", "--vault", "/v", "--photos", "/p"])
    assert col.main() == 3
    assert not any(e["kind"] == "heartbeat" for e in sent)
