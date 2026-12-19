"""画桌前端（2026-11-16）：版本栏按树的先序排、深度给缩进；页面挂在不进导航的 #/space/atelier，地址里的 ?work= 不被切页冲掉。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "hakoniwa" / "static" / "space"


def test_versions_are_ordered_as_a_tree_with_depth():
    script = f"""
import {{ orderVersions }} from {json.dumps((STATIC / 'atelier-tree.js').as_uri())};
const vs = [{{id: 1, parent_id: null}}, {{id: 2, parent_id: 1}}, {{id: 4, parent_id: 1}}, {{id: 3, parent_id: 2}}, {{id: 5, parent_id: null}}];
console.log(JSON.stringify(orderVersions(vs).map(({{v, depth}}) => [v.id, depth])));
"""
    r = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [[1, 0], [2, 1], [3, 2], [4, 1], [5, 0]]


def test_atelier_uses_gallery_navigation_and_keeps_its_own_route():
    """画桌归看图导航，仍能从自己的地址打开作品，也能从看图继续编辑。"""
    shell = (STATIC / "space-shell.js").read_text(encoding="utf-8")
    postures = (STATIC / "space-postures.js").read_text(encoding="utf-8")
    assert "['atelier', '画桌', 'pencil', '', '', 'gallery']" in postures
    assert "createAtelierView(" in shell and "continueGalleryWork(" in shell
    script = f"""
import {{ continueGalleryWork }} from {json.dumps((STATIC / 'space-stay.js').as_uri())};
const calls = [];
const nav = {{
    isCurrent: generation => generation === 1,
    loadAtelier: async () => ({{startFromImage: async (src, title) => {{ calls.push([src, title]); return 42; }}}}),
    open: target => calls.push(target),
}};
await continueGalleryWork({{src: '/art.png', title: '曲绘', generation: 1}}, nav);
await continueGalleryWork({{item: {{kind: 'atelier', workId: 9, versionId: 3}}, generation: 1}}, nav);
console.log(JSON.stringify(calls));
"""
    r = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [["/art.png", "曲绘"], {"workId": 42}, {"workId": 9, "versionId": 3}]
    picker = (STATIC / "wallpaper-picker.js").read_text(encoding="utf-8")
    assert "在画桌里接着改" in picker and "onContinue" in picker


def test_stage_two_tools_are_wired():
    """阶段 2（2026-11-16，用户「接着做阶段 2」）：涂改、当底改、对比、素材、随机池提示、看图页「画桌」一类。"""
    view = (STATIC / "atelier-view.js").read_text(encoding="utf-8")
    tools = (STATIC / "atelier-tools.js").read_text(encoding="utf-8")
    for word in ("'当底改'", "'涂改'", "'对比'", "这张抽到", "{雨天|晴天}"):
        assert word in view, word
    # 蒙版：画布像素尺寸取底图实际宽高；导出时不透明黑底、涂到的地方挖成透明
    assert "painter.start(img.width, img.height)" in view
    assert "o.fillStyle = '#000'" in tools and "globalCompositeOperation = 'destination-out'" in tools
    # 返回键：先关素材、对比、涂抹，再回作品列表
    assert view.index("if (picker.open)") < view.index("if (comparing) { stopCompare(); return true; }") < view.index("if (work) { openHome(); return true; }")
    picker = (STATIC / "wallpaper-picker.js").read_text(encoding="utf-8")
    mine = (STATIC / "gallery-mine.js").read_text(encoding="utf-8")
    assert "from './gallery-mine.js'" in picker
    assert "/api/atelier/results?scope=works" in mine
    assert "'回画桌接着改'" in picker


def test_ref_column_accepts_one_or_many_and_refuses_the_rest():
    """参考图一次选 1 到 16 张（对齐 GPT Image /images/edits 官方上限）。超过的整批拒绝，不截成前几张。只选一张时不算「全部当参考图」。"""
    script = f"""
import {{ planRefAdds, splitRefText, REF_MAX }} from {json.dumps((STATIC / 'atelier-refs.js').as_uri())};
const one = planRefAdds(0, 1);
const many = planRefAdds(0, 9);
const over = planRefAdds(0, 17);
const room = planRefAdds(15, 2);
const full = planRefAdds(16, 1);
const empty = planRefAdds(1, 0);
console.log(JSON.stringify({{
  max: REF_MAX,
  one, many, over, room, full, empty,
  split: splitRefText(' https://a.test/1.png，https://b.test/2.png、/api/atelier/images/3/image '),
  commaUrl: splitRefText('https://gakumas.test/a.png?x=1,2'),
  commaPair: splitRefText('https://a.test/1.png,https://b.test/2.png'),
}}));
"""
    r = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert got["max"] == 16
    assert got["one"] == {"ok": True, "count": 1, "allRef": False}
    assert got["many"] == {"ok": True, "count": 9, "allRef": True}
    assert got["over"]["ok"] is False and got["over"]["reason"] == "too_many" and "少放几张再试" in got["over"]["message"]
    assert "count" not in got["over"]
    assert got["room"]["ok"] is False and "只能再放 1 张" in got["room"]["message"]
    assert got["full"]["ok"] is False and "一次最多放 16 张" in got["full"]["message"]
    assert got["empty"] == {"ok": False, "reason": "empty"}
    assert got["split"] == ["https://a.test/1.png", "https://b.test/2.png", "/api/atelier/images/3/image"]
    assert got["commaUrl"] == ["https://gakumas.test/a.png?x=1,2"]
    assert got["commaPair"] == ["https://a.test/1.png", "https://b.test/2.png"]
    view = (STATIC / "atelier-view.js").read_text(encoding="utf-8")
    assert "multiple: true" in view
    assert "planRefAdds(refCount(), files.length)" in view
    assert "if (!plan.ok)" in view and "plan.message" in view
    assert "allRef: plan.allRef" in view
    assert "urls: items" in view
    assert "`一次可放 1 到 ${REF_MAX} 张：https 网上的图，或站里已有的图`" in view
    # 选多了就先说一声再返回，不会先把文件传上去再丢掉后面的
    change = view.split("refFile.addEventListener('change'", 1)[1].split("async function addRefUrls", 1)[0]
    assert change.index("if (!plan.ok)") < change.index("api('/api/atelier/images'")


def test_stage_three_page_bits():
    """阶段 3（2026-11-16，用户「接着做阶段 3」）：别的 agent 起草的等他点头、她画的角标、导出导入、分支总览。"""
    view = (STATIC / "atelier-view.js").read_text(encoding="utf-8")
    for word in ("'待确认'", "'生成画作'", "/api/atelier/import", "/export`", "'分支总览'", "approve`"):
        assert word in view, word
    # 等他点头时「画」是唯一的实心按钮：底部的「生成」收起来
    assert "goBtn.hidden = isAwaiting(v) && !dirty;" in view
    assert view.index("if (!overview.hidden) { closeOverview(); return true; }") < view.index("if (work) { openHome(); return true; }")


def test_atelier_song_art_binds_directly_and_ask_her_keeps_jargon_out_of_input():
    """回归 chat_msg#884：画桌「设为曲绘」直接走接口绑定（绝不往聊天塞 image_id= 提示词）；「请她改图」走隐式 scope，输入框不填内部 ID。"""
    view = (STATIC / "atelier-view.js").read_text(encoding="utf-8")
    omni = (STATIC / "omni-converse.js").read_text(encoding="utf-8")
    assert "bindAtelierSongArt(" in view
    assert "bindCurrentSongArt()" in view
    for forbidden in ("image_id=", "work_id=", "version_id=", "绑给当前正在听的歌当曲绘"):
        assert forbidden not in view, f"画桌不应再把内部黑话塞进用户聊天输入框：{forbidden}"
    assert "scope: { area: 'atelier'" in view
    assert "scope?.area === 'atelier' ? `想怎么改《" in omni
