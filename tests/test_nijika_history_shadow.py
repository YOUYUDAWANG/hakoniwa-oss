import hashlib
import json
from scripts.nijika_history_shadow import build_shadow, source_messages


def test_archive_versions_restore_firsthand_tool_evidence_in_original_write_order():
    authored = "【主对话】是我写的"
    claim = {"run_id": 98, "start": 1, "end": 2, "length": len(authored),
             "sha256": hashlib.sha256(authored.encode()).hexdigest(), "references": {"chat_file_ids": ["file-a"]}}
    rows = [
        {"id": 1, "role": "user", "content": "旧脉搏\n" + authored, "api_content": "旧观察", "message_uid": "query", "timestamp": 1.5},
        {"id": 2, "role": "user", "content": "补充", "display_kind": "steer", "message_uid": "steer", "timestamp": 3.1},
        {"id": 3, "role": "assistant", "content": "", "tool_calls": [{"id":"tool1"}], "message_uid": "call", "timestamp": 3},
        {"id": 4, "role": "tool", "content": "完整结果", "tool_call_id": "tool1", "message_uid": "result", "timestamp": 3.2},
        {"id": 5, "role": "assistant", "content": "旧摘要", "_compressed_summary": True, "message_uid": "call"},
        {"id": 6, "role": "tool", "content": "缩短的结果", "tool_call_id": "tool1", "message_uid": "result"},
    ]
    archive = json.dumps({"id":"main","messages":rows}).encode()
    shadow = build_shadow(archive, {"session_id":"main","claims":[claim]})
    result = source_messages(shadow)
    assert [m["id"] for m in result] == [1,2,3,4]
    assert result[0]["content"] == authored + "\n[对话文件 ID: file-a]"
    tagged = build_shadow(archive, {"session_id": "main", "claims": [dict(claim, attribution="代聊试验")]})
    assert source_messages(tagged)[0]["content"].endswith("[发言来源：代聊试验]")
    assert result[0]["api_content"] is None and result[-1]["content"] == "完整结果"
    assert json.loads(archive)["messages"] == rows
    assert shadow["unresolved"] == [2] and shadow["original_summaries"] == [5]


def test_rollback_restores_old_view_with_complete_new_exchanges_and_excludes_undone_rows():
    from scripts.nijika_history_rollback import rollback_rows
    import pytest

    def message(row_id, role, text, **kw):
        return dict(id=row_id, message_uid=f"uid-{row_id}", role=role, content=text, **kw)

    seed = [message(1, "user", "旧问题"), message(2, "assistant", "旧回答")]
    old = {"id": "old", "messages": [dict(seed[0], content="旧形态的历史"), seed[1]]}
    checkpoint = {"id": "shadow", "messages": seed}
    delta = [message(3, "user", "切换期间的真问题"),
             message(4, "assistant", "", tool_calls=[{"id": "lookup"}]),
             message(5, "tool", "真实回执", tool_call_id="lookup"),
             message(6, "assistant", "查到的结论"),
             message(7, "assistant", "已经撤回的一句", active=0, compacted=0),
             message(8, "assistant", "主动消息")]
    segment = {"id": "shadow", "end_reason": "compression", "messages": seed + delta}
    tip = {"id": "child", "parent_session_id": "shadow", "messages": [
        dict(delta[5], id=9), message(10, "user", "中途补充", display_kind="steer"),
        message(11, "assistant", "接住补充")]}
    rebuilt = rollback_rows(old, checkpoint, [segment, tip])
    assert [m["id"] for m in rebuilt] == [1, 2, 3, 4, 5, 6, 8, 10, 11]
    assert rebuilt[0]["content"] == "旧形态的历史" and rebuilt[4]["content"] == "真实回执"
    assert rollback_rows(old, checkpoint, [segment, tip]) == rebuilt
    with pytest.raises(ValueError, match="改写或归档不完整"):
        rollback_rows(old, checkpoint, [dict(segment, messages=[dict(seed[0], content="改过"), *seed[1:], *delta])])
    with pytest.raises(ValueError, match="分支"):
        rollback_rows(old, checkpoint, [segment, dict(tip, model_config={"_branched_from": "shadow"})])


def test_empty_attachment_turn_preserves_one_identity_without_guessing():
    import pytest
    from scripts.nijika_history_shadow import digest
    claim = dict(run_id=8, start=100, end=110, length=0, sha256=digest(b""))
    row = dict(id=1, role="user", content="过时的观察", timestamp=103, message_uid="upload")
    def migrate(rows, claims):
        archive = json.dumps({"id": "main", "messages": rows}).encode()
        result = source_messages(build_shadow(archive, {"session_id": "main", "claims": claims}))
        assert json.loads(archive)["messages"] == rows
        return result
    for refs, label in [({"attachments": [91]}, "附件 ID: 91"), ({"chat_file_ids": ["f1"]}, "对话文件 ID: f1")]:
        c = dict(claim, references=refs)
        rows = migrate([row, dict(row, id=2), dict(row, id=3, display_kind="steer", message_uid="s", content="补充")], [c])
        assert rows[0]["content"].strip() == f"[{label}]" and rows[1]["content"] == "补充"
        for claims in ([c, dict(c, run_id=9)], [c, dict(c, run_id=9, length=1, sha256=digest(b"x"))], [claim], [dict(c, sha256="bad")], [dict(c, start=105)]):
            with pytest.raises(ValueError, match="尚未对齐"):
                migrate([row], claims)
        with pytest.raises(ValueError, match="多条不同消息"):
            migrate([row, dict(row, id=2, message_uid="other")], [c])


def test_cloud_receipt_joins_only_its_branch_and_does_not_swallow_post_switch_turns():
    import pytest
    from scripts.nijika_history_shadow import with_deliveries
    from scripts.nijika_history_rollback import rollback_rows
    old = {"id": "main", "messages": [
        dict(id=1, role="user", content="原问题", timestamp=1, message_uid="ask"),
        dict(id=2, role="assistant", content="答复", message_uid="answer")]}
    def posted(i, parent, text, run, **kw):
        return dict(id=i,parent=parent,role="assistant",status="done",speaker="nijika",
                    text=text,run_id=run,stamp=i,probe=False,**{"page":False,"job":None,**kw})
    proof = dict(session_id="main", claims=[dict(run_id=3,start=1,end=2,length=3,
        sha256=hashlib.sha256("原问题".encode()).hexdigest())], branch=[
        posted(10,9,"答复",3,job="ask"), posted(11,10,"单独的页面回答",6,page=True,job="ask"),
        posted(12,11,"送达的提醒",8,job="follow_up"), posted(13,12,"送达的提醒",None)])
    native = source_messages(build_shadow(json.dumps(old).encode(), proof))
    rows = with_deliveries(native,proof["branch"])
    assert [r["content"] for r in rows] == ["原问题","答复","送达的提醒","送达的提醒"]
    assert with_deliveries(rows,proof["branch"]) == rows
    assert len({r["message_uid"] for r in rows}) == 4
    ck = dict(id="trial",messages=rows)
    latest = dict(id="trial",messages=[*rows,dict(id=14,role="user",content="切换后的原话",message_uid="after")])
    assert rollback_rows(old,ck,[latest],proof) == [*old["messages"],latest["messages"][-1]]
    with pytest.raises(ValueError, match="回执"):
        rollback_rows(old,ck,[latest],{**proof,"branch":[*proof["branch"][:-1],{**proof["branch"][-1],"text":"不同的回执"}]})
    with pytest.raises(ValueError, match="分支"):
        with_deliveries(native,[*proof["branch"][:-1],{**proof["branch"][-1],"parent":10}])


def test_only_preexisting_missing_thread_routes_are_proven_by_original_profile(tmp_path):
    import sqlite3
    import pytest
    from scripts.nijika_history_rollback import missing_original_routes
    with sqlite3.connect(tmp_path / 'state.db') as db:
        db.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY)")
        db.executemany("INSERT INTO sessions VALUES(?)", [("original",), ("other",)])
    (tmp_path / "nijika_main_session.json").write_text(json.dumps({"session_id":"original"}))
    (tmp_path / "nijika_thread_sessions.json").write_text(json.dumps({"main":"original","live":"other","formerly-gone":"missing","empty":""}))
    assert missing_original_routes(tmp_path, "original") == {"formerly-gone":"missing"}
    assert missing_original_routes(None, "original") == {}
    with pytest.raises(ValueError, match="切换前"):
        missing_original_routes(tmp_path, "other")
