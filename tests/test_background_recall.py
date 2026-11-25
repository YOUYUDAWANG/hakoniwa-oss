"""后台读经验不应重新开启主会话持久化。"""
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace


def test_background_recall_is_read_only_and_separate(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location(
        "daemon_recall_test", Path(__file__).parents[1] / "deploy/agent_host_15/nijika_hermes_daemon.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    calls = []

    class ReadOnlyDB:
        closed = False

        def __init__(self, **kwargs):
            calls.append(kwargs)

        def close(self):
            self.closed = True

    monkeypatch.setitem(sys.modules, "hermes_state", SimpleNamespace(SessionDB=ReadOnlyDB))

    class IsolatedAgent:
        _session_db = None
        _persist_disabled = True
        closed = False

        def close(self):
            self.closed = True

    class BackgroundAgent(mod.BackgroundRecallMixin, IsolatedAgent):
        pass

    agent = BackgroundAgent()
    agent._recall_db_path = tmp_path / "state.db"
    db = agent._get_session_db_for_recall()
    assert db is not None
    assert agent._get_session_db_for_recall() is db
    assert calls == [{"db_path": tmp_path / "state.db", "read_only": True}]
    assert agent._session_db is None and agent._persist_disabled
    other = BackgroundAgent()
    assert other._recall_db is None  # 后台实例不能共用另一个实例的生命周期。
    agent.close()
    assert db.closed and agent.closed and agent._recall_db is None

    # 存储短暂失败不能把写句柄装回 agent，恢复后可重新读取。
    def unavailable(**kwargs):
        raise OSError("storage unavailable")

    monkeypatch.setitem(sys.modules, "hermes_state", SimpleNamespace(SessionDB=unavailable))
    assert other._get_session_db_for_recall() is None
    assert other._session_db is None and other._persist_disabled
    monkeypatch.setitem(sys.modules, "hermes_state", SimpleNamespace(SessionDB=ReadOnlyDB))
    assert other._get_session_db_for_recall() is not None
    other.close()
