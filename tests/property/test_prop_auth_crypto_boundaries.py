"""长期免疫属性测试：加密边界、隐私基线收敛、权限单调性与页面会话双向隔离。"""

from __future__ import annotations

import asyncio
import json

import pytest
from hypothesis import given, strategies as st

from hakoniwa import auth, chat_scope, privacy_scan, seal

ALL_SCOPES = ("read", "write", "sealed", "mail", "nijika", "together", "music", "watch")


@given(
    base=st.frozensets(st.sampled_from(ALL_SCOPES)),
    extra=st.frozensets(st.sampled_from(ALL_SCOPES)),
    resource=st.sampled_from(tuple(auth.RESOURCES.keys())),
)
def test_auth_scope_monotonicity_and_owner_supremacy(base, extra, resource):
    p_base = auth.Principal(kind="key", name="k1", scopes=base)
    p_more = auth.Principal(kind="key", name="k1", scopes=base | extra)
    if auth.allows(p_base, resource):
        assert auth.allows(p_more, resource)
    owner = auth.Principal(kind="owner", name="me", scopes=frozenset())
    assert auth.allows(owner, resource) is True


@given(
    kind=st.sampled_from(("owner", "key")),
    scopes=st.frozensets(st.sampled_from(ALL_SCOPES)),
)
def test_auth_can_together_matches_resources_table(kind, scopes):
    """不变量（规范 5 / A11）：单一真源——can_together(who) 与 auth.allows(who, 'together') 必须完全等价。"""
    who = auth.Principal(kind=kind, name="caller", scopes=scopes)
    assert auth.can_together(who) == auth.allows(who, "together")


@given(plaintext=st.text(max_size=120))
def test_sealer_string_roundtrip_arbitrary_text(plaintext):
    s = seal.Sealer(seal.new_key())
    ct = s.seal(plaintext)
    if plaintext:
        assert ct != plaintext and ct.startswith(seal.PREFIX)
    assert s.open(ct) == plaintext


@given(corrupted_suffix=st.text(min_size=0, max_size=80))
def test_sealer_open_corrupted_ciphertext_raises_seal_error(corrupted_suffix):
    s = seal.Sealer(seal.new_key())
    with pytest.raises(seal.SealError):
        s.open(seal.PREFIX + corrupted_suffix)


@given(corrupted_suffix=st.binary(min_size=0, max_size=64))
def test_sealer_open_bytes_corrupted_raises_seal_error(corrupted_suffix):
    s = seal.Sealer(seal.new_key())
    with pytest.raises(seal.SealError):
        s.open_bytes(seal.BYTES_PREFIX + corrupted_suffix)


@given(
    text=st.text(min_size=1, max_size=200),
    ctx_a=st.binary(min_size=1, max_size=24),
    ctx_b=st.binary(min_size=1, max_size=24),
)
def test_blind_tokens_domain_separation_and_determinism(text, ctx_a, ctx_b):
    s = seal.Sealer(seal.new_key())
    t1 = s.blind_tokens(text, context=ctx_a)
    t2 = s.blind_tokens(text, context=ctx_a)
    assert t1 == t2 and len(t1) == len(set(t1))
    if ctx_a != ctx_b and t1:
        assert set(t1).isdisjoint(set(s.blind_tokens(text, context=ctx_b)))


@given(
    found=st.dictionaries(
        st.sampled_from(["a.py", "b.py"]),
        st.dictionaries(st.sampled_from(["email", "ip", "private_word"]), st.integers(0, 20), max_size=3),
        max_size=2,
    ),
    allowed=st.dictionaries(
        st.sampled_from(["a.py", "b.py"]),
        st.dictionaries(st.sampled_from(["email", "ip", "private_word"]), st.integers(0, 20), max_size=3),
        max_size=2,
    ),
)
def test_privacy_scan_shrink_monotone_and_zero_grown(found, allowed):
    shrunk = privacy_scan.shrink(found, allowed)
    for path, kinds in shrunk.items():
        for kind, cnt in kinds.items():
            assert cnt <= found.get(path, {}).get(kind, 0)
            assert cnt <= allowed.get(path, {}).get(kind, 0)
    grown, _ = privacy_scan.compare(shrunk, allowed)
    assert grown == {}
    assert json.loads(privacy_scan.dump_baseline({"generic": shrunk, "personal": {}}))["generic"] == shrunk


@given(
    prev_area=st.one_of(st.none(), st.text(min_size=1, max_size=20).filter(lambda x: bool(x.strip()))),
    prev_obj=st.text(max_size=30),
    cur_area=st.one_of(st.none(), st.text(min_size=1, max_size=20).filter(lambda x: bool(x.strip()))),
    cur_obj=st.text(max_size=30),
)
def test_chat_scope_bidirectional_isolation(prev_area, prev_obj, cur_area, cur_obj):
    sealer = seal.Sealer(seal.new_key())
    prev_scope = chat_scope.scope_key({"area": prev_area, "object": prev_obj}) if prev_area else None
    cur_scope = chat_scope.scope_key({"area": cur_area, "object": cur_obj}) if cur_area else None
    sealed_ctx = sealer.seal(json.dumps({"chat_scope": prev_scope} if prev_scope else {}))

    class _FakeConn:
        async def fetchval(self, _sql, _tid):
            return sealed_ctx

    got = asyncio.run(chat_scope.scoped_parent(_FakeConn(), sealer, 42, cur_scope))
    assert got == (42 if prev_scope == cur_scope else None)
