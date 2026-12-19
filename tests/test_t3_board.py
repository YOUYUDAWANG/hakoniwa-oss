"""工坊全局状态板的分组规则（hakoniwa/t3_board.py）。"""

from __future__ import annotations

from datetime import datetime, timezone

from hakoniwa import t3_board, workshop_rules

WSL = {"id": "env-wsl", "label": "WSL T3"}
PEERS = [
    {"environment_id": "env-mac", "label": "🐝", "connected": True},
    {"environment_id": "env-oci", "label": "OCI", "connected": False},
]


def _th(tid: str, status: str, env: str = "env-wsl", **kw):
    return {"thread_id": tid, "environment_id": env, "title": tid, "status": status, "updated_at": "2026-12-13T10:00:00Z", **kw}


def _lane(board, key):
    return next(l for l in board["lanes"] if l["key"] == key)


def _ids(lane):
    return [it["thread_id"] for m in lane["machines"] for it in m["items"]]


def test_threads_land_in_three_lanes_grouped_by_machine():
    threads = [
        _th("run-1", "running"),
        _th("q-1", "queued", env="env-mac"),
        _th("ask-1", "idle", env="env-mac", pending_request={"kind": "user_input", "prompt": "用哪个分支？"}),
        _th("fail-1", "failed", last_error="boom"),
        _th("fail-old", "failed", settled=True),
        _th("done-1", "completed"),
        _th("idle-1", "idle", settled=True),
        _th("odd-1", "mystery"),
    ]
    board = t3_board.build_board(threads, environment=WSL, primary_reachable=True, peers=PEERS, sampled_at="2026-12-13T10:05:00Z")

    assert [l["key"] for l in board["lanes"]] == ["running", "waiting", "done", "unknown"]
    assert board["sampled_at"] == "2026-12-13T10:05:00Z"
    assert board["counts"] == {"running": 2, "waiting": 2, "done": 3, "unknown": 1}

    running = _lane(board, "running")
    assert {m["environment_id"] for m in running["machines"]} == {"env-wsl", "env-mac"}
    mac = next(m for m in running["machines"] if m["environment_id"] == "env-mac")
    assert mac["label"] == "🐝" and mac["online"] is True
    assert mac["items"][0]["reason"] == "排队中"

    waiting = _lane(board, "waiting")
    assert set(_ids(waiting)) == {"ask-1", "fail-1"}
    ask = next(it for m in waiting["machines"] for it in m["items"] if it["thread_id"] == "ask-1")
    assert ask["question"] == "用哪个分支？"
    assert set(_ids(_lane(board, "done"))) == {"fail-old", "done-1", "idle-1"}
    assert _ids(_lane(board, "unknown")) == ["odd-1"]
    assert {m["environment_id"]: m["online"] for m in board["machines"]} == {"env-wsl": True, "env-mac": True, "env-oci": False}


def test_unknown_lane_is_left_out_when_empty_and_unknown_status_is_not_called_done():
    board = t3_board.build_board([_th("a", "running")], environment=WSL, primary_reachable=False)
    assert [l["key"] for l in board["lanes"]] == ["running", "waiting", "done"]
    assert board["machines"][0]["online"] is False
    lane, reason = t3_board.classify({"status": ""})
    assert lane == "unknown" and reason == "状态未知"


def test_subagents_nest_under_parent_and_bubble_up():
    threads = [_th("parent", "idle"), _th("calm", "completed")]
    subs = [
        _th("sub-wait", "waiting", parent_thread_id="parent", is_subagent=True),
        _th("sub-run", "running", parent_thread_id="parent", is_subagent=True),
        _th("sub-done", "completed", parent_thread_id="calm", is_subagent=True),
        _th("sub-lost", "running", parent_thread_id="gone", is_subagent=True),
    ]
    board = t3_board.build_board(threads, subs, environment=WSL, primary_reachable=True)

    waiting = _lane(board, "waiting")
    parent = waiting["machines"][0]["items"][0]
    assert parent["thread_id"] == "parent"
    assert parent["lane_from_child"] is True
    assert parent["reason"].startswith("子任务")
    assert [c["thread_id"] for c in parent["children"]] == ["sub-wait", "sub-run"]

    calm = _lane(board, "done")["machines"][0]["items"][0]
    assert calm["thread_id"] == "calm" and calm["lane_from_child"] is False
    assert [c["thread_id"] for c in calm["children"]] == ["sub-done"]

    lost = _lane(board, "running")["machines"][0]["items"][0]
    assert lost["thread_id"] == "sub-lost" and lost["parent_missing"] is True and lost["is_subagent"] is True
    # 子任务不单独计数，只算挂靠不上的那条
    assert board["counts"]["running"] == 1


def test_subagent_can_hang_under_parent_on_another_machine_when_id_is_unique():
    board = t3_board.build_board(
        [_th("parent", "running", env="env-mac")],
        [_th("child", "running", env="env-wsl", parent_thread_id="parent")],
        environment=WSL,
        peers=PEERS,
    )
    parent = _lane(board, "running")["machines"][0]["items"][0]
    assert [c["thread_id"] for c in parent["children"]] == ["child"]


def test_done_lane_is_capped_and_says_how_many_were_left_out():
    threads = [_th(f"d{i}", "completed", updated_at=f"2026-12-13T{i % 24:02d}:00:00Z") for i in range(t3_board.DONE_LIMIT + 5)]
    done = _lane(t3_board.build_board(threads), "done")
    assert done["count"] == t3_board.DONE_LIMIT + 5
    assert done["truncated"] == 5
    assert len(_ids(done)) == t3_board.DONE_LIMIT


def test_updated_ago_uses_the_shared_wording():
    board = t3_board.build_board([_th("a", "running")], now=datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc))
    assert _lane(board, "running")["machines"][0]["items"][0]["updated_ago"] == "2 小时前"


def test_subagent_detection_recognizes_delegated_threads_and_parents():
    delegated = {
        "id": "thread:delegated-task:abc",
        "projectId": "p",
        "title": "子任务",
        "status": "running",
        "lineage": {"parentThreadId": "th-1", "relationshipToParent": "subagent"},
    }
    assert workshop_rules.is_subagent_thread(delegated) is True
    assert workshop_rules.parent_thread_id(delegated) == "th-1"
    top = {"id": "th-1", "status": "idle"}
    assert workshop_rules.is_subagent_thread(top) is False
    assert workshop_rules.parent_thread_id(top) == ""
