"""续聊沿当前分支查父轮；不必打开长对话里所有旧轮的上下文。"""
import json

import pytest

from hakoniwa import plain_chat
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_find_parent_reads_only_scopes_it_needs_without_a_history_cutoff(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    song = {"area": "music", "object": "song:1"}
    ordinary = sealer.seal('{"main_thread":true}')

    class Reads:
        count = 0

        def open(self, value):
            self.count += 1
            return sealer.open(value)

    async with pool.acquire() as c:
        # 最老一条是这首歌；后面另有 80 轮普通对话。每条都是真实可接的父轮。
        await c.execute("""INSERT INTO butler_runs(id,job,trigger,status,input,thread_id,request_context)
                           SELECT n,'ask','owner','done','',CASE WHEN n>2 THEN n-1 END,
                                  CASE WHEN n=1 THEN $1 ELSE $2 END FROM generate_series(1,81) AS n""",
                        sealer.seal(json.dumps({"chat_scope": song})), ordinary)
        rows = [{"role": "assistant", "run_id": rid} for rid in range(1, 82)]
        reads = Reads()
        assert await plain_chat._chain_run(c, reads, rows, None) == 81
        assert await plain_chat._page_turns(c, reads, rows) == []
        assert reads.count <= 2 + plain_chat.PAGE_TURN_BRIDGE
        assert await plain_chat._chain_run(c, reads, rows, song) == 1

        # 只给出列表中的候选，仍须核对未列出的祖先。坏链或环不能遮住更早的合法轮。
        await c.execute("UPDATE butler_runs SET job='follow_up' WHERE id=40")
        await c.execute("UPDATE butler_runs SET thread_id=81 WHERE id=80")
        sparse = [rows[n - 1] for n in (1, 18, 39, 78, 81)]
        assert await plain_chat._chain_run(c, reads, sparse, None) == 39
        assert await plain_chat._chain_run(c, reads, sparse, song) == 1
