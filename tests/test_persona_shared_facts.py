from datetime import timedelta

import pytest

from hakoniwa import clock, persona_cards
from hakoniwa.seal import Sealer, new_key


@pytest.mark.asyncio(loop_scope="session")
async def test_persona_facts_respect_owner_consent_scope_and_withdrawal(pool, clean):
    sealer = Sealer(new_key())
    today = clock.today()
    async with pool.acquire() as c:
        async def insert(facet, text, shared, status="confirmed", seen=today):
            return await c.fetchval("""INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on,share)
                VALUES ($1,$2,$3,$4,$5,$5,$6) RETURNING id""",
                facet, sealer.seal(text), sealer.seal('[]'), status, seen, shared)
        allowed = await insert("want", "陶艺练习喜欢白釉", True)
        await insert("want", "陶艺练习的私人记录", False)
        await insert("state", "陶艺练习已经过时", True, seen=today-timedelta(days=700))
        await insert("want", "陶艺练习的早先猜测", False, status="proposed")
        facts = await persona_cards._shared_facts(c,sealer,"陶艺练习从哪里开始")
        assert facts == [{"ref": f"portrait:{allowed}", "text": "陶艺练习喜欢白釉"}]
        assert not await persona_cards._shared_facts(c,sealer,"在河边散步")
        await c.execute("UPDATE portrait_items SET share=false WHERE id=$1", allowed)
        assert not await persona_cards._shared_facts(c,sealer,"陶艺练习")
