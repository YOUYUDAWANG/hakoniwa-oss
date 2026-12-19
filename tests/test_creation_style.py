"""Design guide is available before writing a creation, without reading private data."""
import json

import pytest
from hakoniwa.creation_style import CREATION_STYLE_GUIDE
from hakoniwa.sanctuary import handle_mcp_sanctuary_op

@pytest.mark.asyncio
async def test_design_guide_needs_no_database_or_sealer():
    result = await handle_mcp_sanctuary_op(None, None, 'design')
    assert result['ok']
    guide = result['design_guide']
    # 2026-11-14：主页走组件库，不是现编 HTML
    assert 'widget_type' in guide
    assert 'checklist' in guide and 'countdown' in guide
    assert 'placement="desk"' in guide or "placement=\"desk\"" in guide
    assert '今天' in guide and '主页' in guide
    assert '<meta ... sandbox>' in guide and 'alert()/confirm()/prompt()' in guide and '零控制台报错' in guide
    assert CREATION_STYLE_GUIDE == guide


@pytest.mark.asyncio(loop_scope='session')
async def test_chat_interaction_creates_once_reuses_and_does_not_take_over_desk(pool, clean, settings):
    from hakoniwa import sanctuary
    from hakoniwa.seal import Sealer
    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        async def run(op, **args):
            return await handle_mcp_sanctuary_op(conn, seal, op, **args)

        guide = (await run("design"))["design_guide"]
        assert "inline_markdown" in guide and "data-chat-state" in guide
        code = '<button onclick="this.textContent=42">揭晓</button>'
        auto = await run("inline", title="试一下", code_html=code)
        other = await run("inline", title="试一下", code_html=code)
        assert auto["slug"] != other["slug"]
        assert auto["inline_markdown"] == f'[试一下](hakoniwa://creation/{auto["slug"]})'
        assert (await run("get", slug=auto["slug"]))["creation"]["code_html"] == code
        with pytest.raises(sanctuary.SanctuaryError):
            await run("show")
        with pytest.raises(sanctuary.SanctuaryError):
            await run("inline", title="空")
        args = dict(slug="swing-demo", title="听听两种节奏",
                    code_html='<input type="range" id="delayMs" data-chat-state>')
        first = await run("inline", **args)
        assert first["inline_markdown"] == "[听听两种节奏](hakoniwa://creation/swing-demo)"
        assert "code_html" not in str(first)
        obj = (await run("get", slug=args["slug"]))["creation"]
        assert obj["placement"] == "library" and not obj["pinned"]
        assert obj["code_html"] == args["code_html"]
        await sanctuary.kv_set(conn, seal, obj["id"], "chat_controls", json.dumps({
            "id": obj["id"], "slug": obj["slug"], "version": 1, "controls": {"delayMs": 150},
        }))
        with pytest.raises(sanctuary.SanctuaryError):
            await run("inline", **{**args, "code_html": "<p>碰巧重名</p>"})
        shown = await run("show", slug=args["slug"])
        assert shown["inline_markdown"] == first["inline_markdown"]
        assert shown["version"] == 1 and shown["reader_state"] == {"delayMs": 150}
        assert (await run("get", slug=args["slug"]))["creation"]["code_html"] == args["code_html"]
        assert (await run("update", slug=args["slug"], base_version=1, title="再听"))["inline_markdown"] == "[再听](hakoniwa://creation/swing-demo)"
        with pytest.raises(sanctuary.SanctuaryError):
            await run("inline", **args, placement="desk")
        with pytest.raises(sanctuary.SanctuaryError):
            await run("inline", **{**args, "slug": "123"})
        with pytest.raises(sanctuary.SanctuaryNotFoundError):
            await run("show", slug="missing-one")

@pytest.mark.asyncio(loop_scope='session')
async def test_placement_keeps_identity_and_saved_values(pool, clean, settings):
    from hakoniwa import sanctuary
    from hakoniwa.seal import Sealer
    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        made = await sanctuary.create_creation(
            conn,
            slug='desk-list',
            kind='mini_tool',
            title='代买',
            placement='desk',
            widget_type='checklist',
            widget_spec={'title': '代买', 'items': [{'id': 'x', 'label': '毛巾'}]},
        )
        await sanctuary.kv_set(conn, seal, made['id'], 'checked', 'yes')
        updated = await sanctuary.update_creation(conn, made['id'], placement='library')
        assert updated['id'] == made['id']
        assert updated['placement'] == 'library'
        assert updated['widget_type'] == 'checklist'
        assert await sanctuary.kv_get(conn, seal, made['id'], 'checked') == 'yes'
        assert next(c for c in await sanctuary.list_creations(conn) if c['slug'] == 'desk-list')['placement'] == 'library'
        with pytest.raises(sanctuary.SanctuaryError):
            await sanctuary.update_creation(conn, made['id'], placement='unknown')
