"""Design guide is available before writing a creation, without reading private data."""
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
    assert CREATION_STYLE_GUIDE == guide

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
