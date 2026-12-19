"""同句同名双单的原件不能互借；仅合成回执，无模型或执行器。"""

import json
from unittest.mock import AsyncMock

import pytest

from hakoniwa import atelier, bg_control_tool, blobstore, confirm_cards, hands, http_core, nijika_bridge, plain_chat, workshop_state
from test_atelier import _png
from test_bg_control import HER, _claim, _ctl, _dispatch
from test_butler import OWNER
from test_dispatch_recall import _item, _turn
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
async def test_locate_only_the_selected_receipt(pool, chat_clean, settings, monkeypatch):
    monkeypatch.setattr(nijika_bridge, "_push_told", AsyncMock())
    gateway = Gateway()
    async with running(settings, monkeypatch, gateway) as client, pool.acquire() as c:
        st = http_core.state
        seal = st.sealer
        tid = await new_thread(client)
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
        origin, run, front = await _owner(c, st, tid, "同名研究，各看一份")
        first, second = [await _item(c, seal, run, event) for event in ("paper-a", "paper-b")]
        await workshop_state.register_nijika_watch(st, env_id="lab", thread_id="twin", title="同名研究",
                                              tell_thread=tid, owner_task_id=front, sent="started")
        bg = await _dispatch(st, monkeypatch, run, front, "同名研究")
        assert (await _claim(pool, seal))["task_id"] == bg
        assert (await _ctl(st, "amend", bg, "只看夜景版"))["ok"]
        assert (await _ctl(st, "stop", bg))["ok"]
        await nijika_bridge.complete_task(pool, seal, None, {
            "task_id": bg, "status": "done", "reply": "同名后台旧稿", "unconsumed_steer": "只看夜景版"})
        await workshop_state.sync_after_t3_interrupt(st, env_id="lab", thread_id="twin")
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", front)
        await c.execute("UPDATE butler_runs SET status='done' WHERE id=$1", run)

        async def claim(event, iid):
            assert await hands.save_report(c, seal, event, "合成材料" + event) == iid
            task = (await nijika_bridge.poll_and_claim(pool, seal, host="test", wait_sec=0, lane="bg"))["task"]
            assert task["context"]["item_id"] == iid
            return task["task_id"]

        png = _png((3, 5))
        work = await atelier.create_work(c, seal, title="同名研究", actor="song_art")
        image = await atelier.store_image(c, png, actor="song_art", role="result", version_id=work["version_id"],
                                          sealer=seal, blob_dir=settings.blob_dir)
        url = image["url"]
        first_reply = await claim("paper-a", first)
        await nijika_bridge.complete_task(pool, seal, None, {
            "task_id": first_reply, "status": "done", "reply": f"原图在这里：[图]({url})"})
        second_reply = await claim("paper-b", second)
        await confirm_cards.verify_dispatch(c, st.brain.env(), second, "cancelled", "合成停止", OWNER)
        await nijika_bridge.complete_task(pool, seal, None, {
            "task_id": second_reply, "status": "done", "reply": f"另一单的迟到回执：[旧图]({url})"})

        async def select(item):
            scope = {"area": "desk", "object": f"item:{item}"}
            context = await plain_chat._extra({"scope": scope}, OWNER)
            prompt = "上次那件事后来呢"
            mid, rid = await _turn(c, seal, tid, prompt, context=json.dumps(context))
            await c.execute("UPDATE butler_runs SET status='running' WHERE id=$1", rid)
            task_id = await nijika_bridge.enqueue_chat(c, seal, prompt=prompt, run_id=rid,
                context={**context, "chat_thread_id": tid, "origin_message_id": mid})
            claimed = (await nijika_bridge.poll_and_claim(pool, seal, host="test", wait_sec=0, lane="chat"))["task"]
            assert claimed["task_id"] == task_id and claimed["context"]["chat_scope"] == scope
            monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta",
                                lambda: {"run_id": rid, "task_id": task_id, "lane": "chat"})
            return task_id

        async def status(**kwargs):
            return await bg_control_tool.control_op(st, HER, op="status", task_id=0, **kwargs)

        question = await select(first)
        for source in ("workshop", "background"):
            crossed = await status(source=source, query="同名研究")
            assert crossed["match"] == "not_found" and not crossed.get("artifacts")
        stopped = await status(source="workshop", origin_message_id=origin)
        assert stopped["status"] == "stop_requested" and not stopped["artifacts"], stopped
        background = await status(source="background", origin_message_id=origin)
        assert background["task_id"] == bg and background["receipt"]["stop_requested"]
        assert background["receipt"]["latest_goal"] == "not_met_by_this_run"
        result = await status()
        assert result["match"] == "unique" and result["item_id"] == first, result
        assert result["delivery_message_id"] and [a["url"] for a in result["artifacts"]] == [url]
        assert (await client.get(url)).content == png
        key = await c.fetchval("SELECT blob_key FROM atelier_images WHERE id=$1", image["id"])
        path = blobstore.blob_path(key, "atelier_images", blob_dir=settings.blob_dir)
        offline = path.with_suffix(".offline")
        path.rename(offline)
        try:
            unavailable = await status(query="同名研究")
            assert unavailable["delivery_message_id"] == result["delivery_message_id"]
            assert not unavailable["artifacts"] and unavailable["unavailable_artifacts"] == 1
            assert (await client.get(url)).status_code == 404
            # 双读迁移只接受同一原件，等长的另一张也不行。
            await c.execute("UPDATE atelier_images SET image=$2 WHERE id=$1", image["id"], png)
            assert (await status())["artifacts"] == result["artifacts"] and (await client.get(url)).content == png
            await c.execute("UPDATE atelier_images SET image=$2 WHERE id=$1", image["id"], png[::-1])
            assert (await status())["unavailable_artifacts"] == 1 and (await client.get(url)).status_code == 503
            await c.execute("UPDATE atelier_images SET image=NULL WHERE id=$1", image["id"])
        finally:
            offline.rename(path)
        assert (await status(source="dispatch", origin_message_id=origin))["artifacts"] == result["artifacts"]
        with monkeypatch.context() as mp:
            mp.setattr(plain_chat, "MAX_MEDIA_UPLOAD", len(png) - 1)
            over = await status()
            assert not over["artifacts"] and over["unverified_artifacts"] == 1
        original = path.read_bytes()
        try:
            path.write_bytes(original + b"x")
            with monkeypatch.context() as mp:
                get = AsyncMock(wraps=blobstore.get_async)
                mp.setattr(blobstore, "get_async", get)
                assert (await status())["unavailable_artifacts"] == 1
                assert (await client.get(url)).status_code == 503
                get.assert_not_awaited()
            for damaged in (b"", original[:-1], original[:-1] + bytes([original[-1] ^ 1])):
                path.write_bytes(damaged)
                broken = await status()
                assert broken["delivery_message_id"] == result["delivery_message_id"]
                assert not broken["artifacts"] and broken["unavailable_artifacts"] == 1
                assert (await client.get(url)).status_code == (await client.head(url)).status_code == 503
                assert (await client.get(url, headers={"Range": "bytes=0-1"})).status_code == 503
        finally:
            path.write_bytes(original)
        assert (await client.head(url)).status_code == 200
        assert (await client.get(url, headers={"Range": "bytes=0-1"})).content == png
        assert (await status())["artifacts"] == result["artifacts"]
        remote = AsyncMock(return_value=(png, "image/png"))
        monkeypatch.setattr(atelier, "_fetch_gphotos_bytes", remote)
        gm = await c.fetchval(
            """INSERT INTO gallery_media (kind,local_key,local_src,cat,title)
               VALUES ('song_art',$1,$2,'song_art','合成') RETURNING id""", str(image["id"]), url)
        await c.execute("UPDATE atelier_images SET blob_key=NULL,gallery_media_id=$2 WHERE id=$1", image["id"], gm)
        external = await status()
        assert not external["artifacts"] and external["unverified_artifacts"] == 1
        remote.assert_not_awaited()
        assert (await client.get(url)).content == png
        remote.assert_awaited_once()
        await c.execute("DELETE FROM gallery_media WHERE id=$1", gm)
        assert (await status())["unavailable_artifacts"] == 1 and (await client.get(url)).status_code == 404
        await c.execute("UPDATE atelier_images SET image=$2 WHERE id=$1", image["id"], png)
        assert (await status())["artifacts"] == result["artifacts"] and (await client.get(url)).content == png
        await nijika_bridge.complete_task(pool, seal, None, {"task_id": question, "status": "done", "reply": "合成回合结束"})
        await select(second)
        second_result = await status()
        assert second_result["item_id"] == second and second_result["receipt"]["state"] == "cancelled"
        assert not second_result["delivery_message_id"] and not second_result["artifacts"]
        assert not gateway.calls
