"""Cross-source contract, simulated producer boundaries; no external tools or models."""
from datetime import datetime, timezone
import json
import pytest
from hakoniwa import atelier, bg_control_tool, confirm_cards, hands, http_core, music_song_art as art
from hakoniwa import nijika_bridge, plain_chat, t3_workspace, workshop_kettu, workshop_state
from test_bg_control import HER, _claim, _dispatch, _ctl
from test_plain_chat import running, Gateway, chat_clean
from test_oauth import _owner_session
from test_atelier import _png

TITLE = "曲绘 · 纸月"
ENV, TH = workshop_kettu.ENV_ID, "matrix-thread"


@pytest.mark.asyncio(loop_scope="session")
async def test_original_source_matrix(pool, chat_clean, settings, monkeypatch):
    calls = []
    async def send(st, tid, msg, **kw):
        assert kw["environment"] == ENV and tid == TH
        calls.append((kw["mode"], msg))
        return {"thread_id":tid, "environment_id":ENV, "environment_label":"synthetic",
                "status":"steered" if kw["mode"]=="steer" else "started"}
    async def rpc_call(action, payload=None, **_kw):
        assert action == "interrupt" and (payload or {}).get("thread_id") == TH
        calls.append(("interrupt", TH))
        return {"ok":True}
    async def noop(*a, **kw): return None
    monkeypatch.setattr(nijika_bridge, "_push_told", noop)
    monkeypatch.setattr(t3_workspace, "run_workshop_sync", noop)
    monkeypatch.setattr(workshop_kettu, "enabled", lambda *_a, **_kw: True)
    monkeypatch.setattr(workshop_kettu, "rpc_call", rpc_call)
    monkeypatch.setattr(t3_workspace, "_send_thread_unified", send)
    monkeypatch.setattr(atelier, "kick", lambda *a, **kw: pytest.fail("no drawing worker allowed"))
    monkeypatch.setattr(atelier, "startup", noop)
    monkeypatch.setattr(atelier, "drain", noop)
    async with running(settings, monkeypatch, Gateway(), owner=False) as a:
        st = http_core.state
        seal = st.sealer
        sess = await _owner_session(pool, settings)
        a.cookies.set("hk_session", sess)
        async def new_thread():
            res = await a.post("/api/chat/threads",json={}, headers={"Origin":st.settings.origin})
            return res.json()["thread"]["id"]
        tid, other = await new_thread(), await new_thread()

        async def origin(tid, question):
            async with pool.acquire() as c:
                mid = await c.fetchval(
                    """INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status)
                       VALUES ($1,(SELECT max(id) FROM chat_messages WHERE thread_id=$1),'user','user',$2,'done') RETURNING id""",
                    tid, plain_chat._seal_parts(st.sealer, [{"type": "text", "text": question}]))
                rid = await c.fetchval(
                    "INSERT INTO butler_runs(job,trigger,model,input,status,origin_thread_id,origin_message_id) VALUES ('ask','owner','hermes-nijika',$1,'running',$2,$3) RETURNING id",
                    st.sealer.seal(question), tid, mid)
                await c.execute(
                    "INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status,run_id) VALUES ($1,$2,'assistant','nijika',$3,'done',$4)",
                    tid, mid, plain_chat._seal_parts(st.sealer, [{"type": "text", "text": "处理合成委托。"}]), rid)
                qid = await nijika_bridge.enqueue_task(c,seal, sender="owner", task_kind="user_chat", priority="urgent",
                        run_id=rid,job="ask",prompt=question,context={"chat_thread_id":tid,"origin_message_id":mid,"actor":"owner:test"})
                await c.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1",qid)
            monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"run_id":rid,"task_id":qid,"lane":"chat"})
            return mid,rid,qid
        async def legacy(t, key):
            mid, rid, _ = await origin(t, TITLE+" 传统核查"+key)
            async with pool.acquire() as c:
                iid = await confirm_cards.create(c,seal,run_id=rid,key="dispatch:"+key,mode="done",kind="派活",title=TITLE,why="",
                    action={"type":"dispatch","task":"合成目标"+key,"project":"合成","to":"synthetic","mode":"check"},status="accepted",
                    exec_={"hand":"synthetic","mode":"check","event_id":key,"state":"sent"})
            return mid,iid
        async def project(status, note, run):
            now = datetime.now(timezone.utc)
            completed_at = now if status == "completed" else None
            async with pool.acquire() as c:
                await c.execute(
                    """INSERT INTO t3_threads (
                           environment_id, environment_label, thread_id, project, title_sealed,
                           status, active_run_id, latest_run_id, latest_message_sealed,
                           last_run_completed_at, updated_at, synced_at
                       ) VALUES ($1, 'synthetic', $2, '合成', $3, $4, $5, $6, $7, $8, $9, $9)
                       ON CONFLICT (environment_id, thread_id) DO UPDATE SET
                           status=EXCLUDED.status, active_run_id=EXCLUDED.active_run_id,
                           latest_run_id=EXCLUDED.latest_run_id,
                           latest_message_sealed=EXCLUDED.latest_message_sealed,
                           last_run_completed_at=COALESCE(EXCLUDED.last_run_completed_at, t3_threads.last_run_completed_at),
                           updated_at=EXCLUDED.updated_at, synced_at=EXCLUDED.synced_at""",
                    ENV, TH, seal.seal(TITLE), status,
                    run if status == "running" else "", run,
                    seal.seal(note), completed_at, now,
                )
        async def ws(op,msg):
            out = await t3_workspace.nijika_t3_op(st,HER,op=op,thread_id=TH,environment=ENV,title=TITLE,project="合成",message=msg)
            assert out["ok"],out
            if op!="interrupt": assert out["watch_registered"]
        async def recall(**kw):
            return await bg_control_tool.control_op(st,HER,op="status",task_id=kw.pop("task_id",0),**kw)
        async def snapshot():
            async with pool.acquire() as c:
                data = [await c.fetch(f"SELECT * FROM {tab} ORDER BY 1") for tab in (
                        "nijika_inbox","hand_reports","butler_items","t3_threads","atelier_jobs","atelier_images","music_song_art","chat_messages","chat_threads")]
                return data, await workshop_state._load_nijika_watches(c), list(calls)
        mid_bg,rid,qid = await origin(tid, TITLE+" 后台初稿")
        bid = await _dispatch(st,monkeypatch,rid,qid,TITLE)
        assert (await _claim(pool,seal))["task_id"]==bid
        await nijika_bridge.apply_progress(pool,None,{"task_id":bid,"tool_done":{"id":"synthetic","tool":"synthetic"}})
        mid_d,iid = await legacy(tid,"fixture01")
        mid_other,iid_other = await legacy(other,"fixture02")
        mid_w,_,_ = await origin(tid, TITLE+" 工坊直连初稿")
        await ws("send","工坊初稿")
        await project("running","工坊开始","r1")
        async with pool.acquire() as c:
            w = (await workshop_state._load_nijika_watches(c))[ENV+":"+TH]
            assert w["tell_thread"] == tid
            print("watch origin:", w.get("origin_message_id"),"expected:",mid_w)
            # Reuse inert test bytes as a finished image, not a new generation.
            raw = _png((16,16))
            work = await atelier.create_work(c,seal,title=TITLE,segments={"subject":"旧稿已交付的样张"},actor=art.SONG_ART)
            im = await atelier.store_image(c,raw,actor="owner:test",role="result",version_id=work["version_id"],sealer=seal,blob_dir=settings.blob_dir)
            await c.execute("""INSERT INTO music_song_art(song_id,variant,title,status,atelier_work_id,atelier_image_id)
                         VALUES('prior-song','prior-variant',$1,'ready',$2,$3)""",TITLE,work["work_id"],im["id"])
            wid,vid = await atelier.enqueue_work_version(c,seal,title=TITLE,author=art.SONG_ART,segments={"subject":"无原委托的曲绘样本"},
                         params={"n":1},refs=[],actor="owner:test",purpose=art.IMAGE_PURPOSE,awaiting=True)
            jid = await c.fetchval("SELECT id FROM atelier_jobs WHERE version_id=$1",vid)
            await c.execute("INSERT INTO music_song_art(song_id,variant,title,status,atelier_work_id) VALUES('matrix-song','matrix-variant',$1,'pending',$2)",TITLE,wid)
        await origin(tid,"后台初稿改成校验新案")
        before_control = await snapshot()
        initial = await recall(query="纸月")
        print("before amend:",initial)
        assert before_control==await snapshot()
        assert (await _ctl(st,"amend",bid,"只校验新案"))["goal_rev"]==2
        mid_steer,_,amend_qid = await origin(tid,"工坊改成新稿")
        await ws("steer","工坊新稿")
        mid_final,_,_ = await origin(tid,"第二次改成夜景版")
        await ws("steer","工坊夜景版")
        async with pool.acquire() as c:
            assert (await atelier.cancel(c,jid,sealer=seal))["state"]=="canceled"
        await origin(tid,"工坊叫停")
        await ws("interrupt","工坊叫停")
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT status FROM t3_threads WHERE environment_id=$1 AND thread_id=$2",ENV,TH)=="interrupted"
            assert await c.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1",bid)=="claimed"
            assert await c.fetchval("SELECT exec->>'state' FROM butler_items WHERE id=$1",iid)=="sent"
        await origin(tid,"后台也停下")
        assert (await _ctl(st,"stop",bid))["state"]=="stopping"
        await nijika_bridge.complete_task(pool,seal,None,{"task_id":bid,"status":"done","reply":"后台旧稿 [查看]("+im["url"]+")","unconsumed_steer":"只校验新案"})
        async with pool.acquire() as c:
            for key,expected in (("fixture01",iid),("fixture01",iid),("fixture02",iid_other)):
                assert await hands.save_report(c,seal,key,"传统晚报"+key)==expected
            assert await c.fetchval("SELECT count(*) FROM hand_reports WHERE item_id=$1",iid)==1
            assert await c.fetchval("SELECT exec->>'state' FROM butler_items WHERE id=$1",iid)=="needs_review"
            assert await c.fetchval("SELECT state FROM atelier_jobs WHERE id=$1",jid)=="canceled"
        await project("completed","工坊旧稿","r1")
        for n in range(23):
            await origin(tid, f"无关闲聊 {n}")
        for n in range(7):
            await legacy(other, f"工坊改成新稿-外部-{n}")
        _,_,front = await origin(tid, "纸月后来如何？")
        snap = await snapshot()
        common = await recall(query="纸月")
        bg = await recall(origin_message_id=mid_bg)
        d = await recall(origin_message_id=mid_d)
        w = await recall(origin_message_id=mid_w)
        print("sources:",mid_bg,mid_d,mid_w,"external:",mid_other,"steer:",mid_steer)
        revised = await recall(origin_message_id=mid_steer)
        print("steer_lookup:",revised)
        print("mixed:",common,"\nbg:",bg,"\nlegacy:",d,"\nworkshop:",w)
        assert bg["match"]=="unique" and bg["task_id"]==bid
        assert bg["receipt"]["outcome"]=="previous_goal" and bg["receipt"]["stop_requested"]
        assert bg["receipt"]["latest_goal"]=="not_met_by_this_run"
        xhr=await a.get(im["url"])
        assert xhr.status_code==200 and xhr.content==raw
        print("published art:",im["url"],"raw accessible:",xhr.status_code,"recalled:",bg["artifacts"])
        assert (await recall(query="只校验新案"))["task_id"]==bid
        assert (await recall(origin_message_id=mid_other))["match"]=="not_found"
        assert (await recall(query="无原委托的曲绘样本"))["match"]=="not_found"
        assert (await recall(query="fixture02"))["match"]=="not_found"
        assert "fixture02" not in json.dumps([common,bg,d,w]) and "matrix-song" not in json.dumps([common,bg,d,w])
        assert calls==[("auto","工坊初稿"),("steer","工坊新稿"),("steer","工坊夜景版"),("interrupt",TH)]
        if common["match"] == "ambiguous":
            for src, allowed in (("background", {mid_bg}), ("dispatch", {mid_d}), ("workshop", {mid_w,mid_steer})):
                out = await recall(query="纸月",source=src)
                print("filtered:",src,out.get("match"),out.get("origin",{}).get("origin_message_id"))
                assert out["match"]=="unique" and out["source"]==src and out["origin"]["origin_message_id"] in allowed
            assert (await recall(origin_message_id=mid_d, source="background"))["match"]=="not_found"
            assert (await recall(origin_message_id=mid_bg, source="dispatch"))["match"]=="not_found"
            assert (await recall(origin_message_id=mid_d, source="workshop"))["match"]=="not_found"
        latest = await recall(origin_message_id=mid_final)
        middle_term = await recall(query="工坊改成新稿")
        assert await snapshot()==snap
        mid_same, _ = await legacy(tid, "工坊改成新稿")
        _,_,front = await origin(tid, "刚才那句改动呢？")
        snap = await snapshot()
        shared = await recall(query="工坊改成新稿")
        print("middle anchor, term, after same-term dispatch:", revised.get("match"), middle_term.get("match"), shared.get("match"))
        assert all(row.get("origin") == w["origin"] and row.get("status") == "stop_requested"
                   for row in (revised, middle_term, latest))
        assert shared["match"] == "ambiguous"
        assert {(row["source"], row["origin_message_id"]) for row in shared["choices"]} == {
            ("workshop", mid_w), ("dispatch", mid_same)}
        assert "工坊旧稿" not in json.dumps(shared, ensure_ascii=False)
        assert await snapshot()==snap
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,wake,trusted_input}','false') WHERE id=$1",amend_qid)
        assert (await recall(origin_message_id=mid_steer))["match"]=="not_found"
        assert (await recall(query="工坊改成新稿", source="workshop"))["match"]=="not_found"
        assert (await recall(origin_message_id=mid_final))["status"]=="stop_requested"
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,wake,trusted_input}','false') WHERE id=$1",front)
        snap = await snapshot()
        for mid in (mid_bg,mid_d,mid_w):
            assert (await recall(origin_message_id=mid))["ok"] is False
        assert (await recall(query="纸月"))["ok"] is False
        assert await snapshot()==snap
        assert (await a.get(f"/api/chat/threads/{tid}")).status_code==200
        await st.passkeys.logout(sess)
        assert (await a.get(f"/api/chat/threads/{tid}")).status_code==401
        assert (await a.get(im["url"])).status_code==401
        print("PASS control isolation, duplicate late report, stale + stop, external exclusion, unlinked art exclusion, reads unchanged, turn/session revocation")
        assert initial["match"]=="ambiguous",initial
        assert {o["origin_message_id"] for o in initial["choices"]}=={mid_bg,mid_d,mid_w}
        assert common["match"]=="ambiguous",common
        picked={o["origin_message_id"] for o in common["choices"]}
        assert picked=={mid_bg,mid_d,mid_w}
        assert [f["url"] for f in bg["artifacts"]]==[im["url"]]
        assert d["item_id"]==iid and d["receipt"]["state"]=="needs_review" and d["receipt"]["latest_goal"]=="unverified"
        assert d["match"]==w["match"]=="unique"
        assert d["source"]=="dispatch" and w["source"]=="workshop"
        assert not d["artifacts"] and not w["artifacts"]
        assert "工坊旧稿" not in w.get("summary","")
        assert w["stop_requested"] and w["status"]=="stop_requested" and not w["release_verified"]
        assert w["origin"]["origin_message_id"]==mid_w and w["origin"]["latest_message_id"]==mid_final
        assert revised["origin"]==w["origin"] and revised["status"]=="stop_requested"
        assert len({o["source"] for o in common["choices"]})==3
