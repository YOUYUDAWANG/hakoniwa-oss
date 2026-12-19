from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import commission_recall


def _choice(origin_id, when):
    return {"origin_message_id": origin_id, "title": "同名委托", "commission": "合成原话", "when": when}


def _adapter(found, partial=False):
    return SimpleNamespace(
        find_candidates=AsyncMock(return_value=(found, partial)),
        read_candidate=AsyncMock(return_value={"ok": True, "artifacts": []}),
    )


@pytest.mark.asyncio
async def test_cross_source_ambiguity_does_not_read_unselected_evidence():
    background = _adapter([_choice(1, "2026-12-11T23:00:00+00:00")])
    dispatch = _adapter([_choice(1, "2026-12-12T10:00:00+09:00")])
    workshop = _adapter([_choice(2, "2026-12-11T23:30:00+00:00")])
    sources = dict(background=background, dispatch=dispatch, workshop=workshop)
    result = await commission_recall.read(None, None, thread_id=10, current_message_id=3, query="同名", providers=sources)
    assert result["match"] == "ambiguous"
    assert [c["source"] for c in result["choices"]] == ["dispatch", "workshop", "background"]
    for adapter in sources.values():
        adapter.read_candidate.assert_not_called()
    result = await commission_recall.read(None, None, thread_id=10, current_message_id=3,
                                           source="workshop", origin_message_id=2, providers=sources)
    assert result["match"] == "unique" and result["origin"]["source"] == "workshop"
    assert workshop.find_candidates.await_args.kwargs["origin_message_id"] == 2
    assert workshop.read_candidate.await_args.kwargs["thread_id"] == 10
    dispatch.read_candidate.assert_not_called()


@pytest.mark.asyncio
async def test_truncated_source_cannot_prove_a_unique_match_elsewhere():
    background = _adapter([_choice(1, "2026-12-11T23:00:00+00:00")])
    dispatch = _adapter([], partial=True)
    result = await commission_recall.read(None, None, thread_id=10, current_message_id=3,
                                           providers={"background": background, "dispatch": dispatch})
    assert result["match"] == "incomplete"
    background.read_candidate.assert_not_called()



@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["posted", "silent", "unconfirmed"])
async def test_launch_notice_guidance_does_not_equate_write_read_or_completion(state):
    posted = state == "posted"
    workshop = _adapter([_choice(2, "2026-12-12T10:00:00+09:00")])
    workshop.read_candidate.return_value = {
        "ok": True, "launch_scope": "attempt", "status": "launch_failed",
        "notice_delivery": state,
        "delivery_message_id": 6 if posted else None, "artifacts": [],
    }
    result = await commission_recall.read(
        None, None, thread_id=10, current_message_id=8, origin_message_id=2,
        providers={"workshop": workshop},
    )
    assert result["delivery_message_id"] == (6 if posted else None)
    assert result["notice_delivery"] == state
    assert "只有确认静默" in result["guidance"]
    assert "不等于用户已读" in result["guidance"]
    assert "不要断言没有发过" in result["guidance"]
