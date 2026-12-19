"""个人记忆与日页离线归档导出（GET /api/archive/export，仅限本人）。

把封存的日页（含今日实时汇集）、日记、人生经历、人物与约定、主线目标及个人生活流水
打包成一份零外部依赖的 .zip（内含双击即读的离线手账阅读器 index.html、每日 Markdown 与结构化 JSON），
哪怕十年后服务器不在了，双击 index.html 也能在任意设备上检索与回看每一天。不含任何密钥、Token 或凭证。
"""

from __future__ import annotations

import html
import io
import json
import zipfile
from datetime import datetime
from typing import Any

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import day_page, daytalk, domains, http_core
from .auth import ScopeError
from .seal import Sealer


def _open_maybe(sealer: Sealer, raw: Any) -> str:
    s = str(raw or "")
    if not s:
        return ""
    if s.startswith("enc:v1:"):
        try:
            return sealer.open(s)
        except Exception:  # noqa: BLE001
            return ""
    return s


def _day_markdown(entry: dict[str, Any]) -> str:
    p = entry.get("page") or {}
    lines = [f"# {entry['date']} {p.get('weekday') or ''}".strip(), ""]
    lines.append(f"> {'已定稿封存' if entry.get('frozen') else '实时汇集快照'}")
    lines.append("")
    techo = p.get("techo") if isinstance(p.get("techo"), dict) else None
    if techo and techo.get("chapters"):
        lines.extend(["## 那一天手账", ""])
        if techo.get("lead"):
            lines.extend([f"**{techo['lead']}**", ""])
        for ch in techo["chapters"]:
            lines.append(f"### {ch.get('time') or ''} {ch.get('title') or ''}".strip())
            if ch.get("doing"):
                lines.append(str(ch["doing"]))
            if ch.get("guess"):
                lines.append(f"- 她猜你当时在想：{ch['guess']}")
            fb = ch.get("feedback") or {}
            if fb.get("verdict") == "off_mark":
                lines.append(f"- 你的真实想法补记：{fb.get('note') or '（标了想歪了）'}")
            elif fb.get("verdict") == "spot_on":
                lines.append("- （你标了猜中了）")
            lines.append("")
        if techo.get("overall_guess"):
            lines.extend([f"> 整日观察：{techo['overall_guess']}", ""])
    for j in p.get("journal") or []:
        if j.get("body"):
            lines.extend(["## 日记", "", str(j["body"]).strip(), ""])
    if p.get("words"):
        lines.extend(["## 那天说的话", ""])
        for w in p["words"]:
            at = f"`{w['at']}` " if w.get("at") else ""
            where = f"（{w['where']}）" if w.get("where") else ""
            lines.append(f"- {at}{w.get('text') or ''}{where}")
        lines.append("")
    top_songs = (p.get("music") or {}).get("top") or []
    if top_songs:
        lines.extend(["## 在听的歌", ""])
        for s in top_songs:
            artist = f" — {s['artist']}" if s.get("artist") else ""
            lines.append(f"- 《{s.get('title') or ''}》{artist}（{s.get('times') or 1} 次）")
        lines.append("")
    if p.get("places") or p.get("schedule"):
        lines.extend(["## 足迹与日程", ""])
        for pl in p.get("places") or []:
            span = f"{pl.get('arrived') or ''}–{pl.get('departed') or ''}".strip("–")
            lines.append(f"- 📍 {pl.get('name') or ''} {span}".strip())
        for sc in p.get("schedule") or []:
            lines.append(f"- 🗓 {sc.get('start_time') or '全天'} {sc.get('title') or ''}".strip())
        lines.append("")
    if p.get("events") or p.get("made"):
        lines.extend(["## 经历与推进", ""])
        for ev in p.get("events") or []:
            lines.append(f"- ★ {ev.get('title') or ''}" + (f"：{ev['detail']}" if ev.get("detail") else ""))
        for md in p.get("made") or []:
            lines.append(f"- ✓ [{md.get('project') or '项目'}] {md.get('title') or ''}")
        lines.append("")
    txs = (p.get("money") or {}).get("items") or []
    if txs:
        lines.extend(["## 个人花销", ""])
        for tx in txs:
            lines.append(f"- {tx.get('category') or '日常'} · {tx.get('merchant') or '记录'}：{tx.get('direction') or '支出'} {tx.get('amount')} {tx.get('currency') or 'JPY'}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def _reader_html(archive: dict[str, Any]) -> str:
    safe_json = json.dumps(archive, ensure_ascii=False).replace("</", "<\\/")
    exp = html.escape(str(archive.get("exported_at") or "")[:16].replace("T", " "))
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>箱庭 · 个人记忆与日页离线归档</title>
<style>
:root{{color-scheme:light dark;--bg:#FAF9F7;--surface:#F2EFE9;--ink:#1A1917;--ink2:#57524B;--ink3:#857E75;--accent:#B45309;--line:rgba(26,25,23,.08)}}
@media(prefers-color-scheme:dark){{:root{{--bg:#121110;--surface:#1C1A18;--ink:#F5F2EB;--ink2:#B8B1A6;--ink3:#7D776E;--accent:#E8A849;--line:rgba(245,242,235,.09)}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.68 -apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans",sans-serif}}
.wrap{{max-width:1080px;margin:0 auto;padding:28px 20px 64px;display:grid;grid-template-columns:260px minmax(0,1fr);gap:28px}}
@media(max-width:760px){{.wrap{{grid-template-columns:1fr;padding:18px 16px 48px}}}}
header{{grid-column:1/-1;display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:12px;padding-bottom:14px;border-bottom:1px solid var(--line)}}
h1{{margin:0;font-size:21px;letter-spacing:-.02em}}.meta{{color:var(--ink3);font-size:13px;font-variant-numeric:tabular-nums}}
input[type=search]{{width:100%;padding:9px 13px;border:1px solid var(--line);border-radius:12px;background:var(--surface);color:var(--ink);font:inherit;font-size:14px}}
.tabs{{display:flex;gap:6px;margin:10px 0}}.tab{{border:0;background:transparent;color:var(--ink2);padding:6px 11px;border-radius:999px;font:inherit;font-size:13px;cursor:pointer}}
.tab.on{{background:var(--surface);color:var(--ink);font-weight:600}}
.list{{display:flex;flex-direction:column;gap:4px;max-height:70vh;overflow:auto;margin-top:10px}}
.day-btn{{text-align:left;border:0;background:transparent;color:var(--ink2);padding:8px 11px;border-radius:10px;font:inherit;font-size:13.5px;cursor:pointer;display:flex;justify-content:space-between}}
.day-btn.on,.day-btn:hover{{background:var(--surface);color:var(--ink)}}
.card{{background:var(--surface);border-radius:18px;padding:22px 24px;margin-bottom:16px}}
h2{{margin:0 0 12px;font-size:18px}}h3{{margin:18px 0 8px;font-size:13px;color:var(--ink3);text-transform:uppercase;letter-spacing:.04em}}
ul{{margin:0;padding-left:18px}}li{{margin:5px 0}}.prose{{white-space:pre-wrap;margin:0}}.pill{{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;color:var(--accent);background:rgba(180,83,9,.12)}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div><h1>箱庭 · 个人记忆归档</h1><div class="meta">导出于 {exp} · 离线可读，无需联网或服务端</div></div>
    <div class="tabs" id="tabs"></div>
  </header>
  <aside>
    <input type="search" id="q" placeholder="搜日期、原话、歌名、地点…" aria-label="检索归档">
    <div class="list" id="nav"></div>
  </aside>
  <main id="stage"></main>
</div>
<script id="archive-data" type="application/json">{safe_json}</script>
<script>
const D = JSON.parse(document.getElementById('archive-data').textContent);
let mode = 'days', sel = D.days[0]?.date || '', kw = '';
const el = (t, a, ...c) => {{ const n = document.createElement(t); for (const [k,v] of Object.entries(a||{{}})) {{ if (k==='onclick') n.onclick=v; else if (v!=null) n.setAttribute(k,v); }} for (const x of c.flat()) if (x!=null && x!==false) n.append(x.nodeType ? x : document.createTextNode(String(x))); return n; }};
const match = (obj) => !kw || JSON.stringify(obj).toLowerCase().includes(kw);
function render() {{
  const tabs = [['days', `那一天 (${{D.days.length}})`], ['life', `日记与经历 (${{D.journal.length + D.events.length}})`], ['people', `人与约定 (${{D.people.length}})`], ['money', `个人流水 (${{D.personal_transactions.length}})`]];
  document.getElementById('tabs').replaceChildren(...tabs.map(([k, lbl]) => el('button', {{class: 'tab'+(mode===k?' on':''), onclick:()=>{{mode=k;render();}}}}, lbl)));
  const nav = document.getElementById('nav'), stage = document.getElementById('stage');
  if (mode === 'days') {{
    const days = D.days.filter(match);
    if (days.length && !days.some(d => d.date === sel)) sel = days[0].date;
    nav.replaceChildren(...days.map(d => el('button', {{class:'day-btn'+(d.date===sel?' on':''), onclick:()=>{{sel=d.date;render();}}}}, el('span',null,`${{d.date}} ${{d.page?.weekday||''}}`), el('span',{{class:'meta'}}, d.frozen?'封存':'实时'))));
    const cur = days.find(d => d.date === sel);
    if (!cur) {{ stage.replaceChildren(el('div',{{class:'card'}},'没有匹配的日页记录。')); return; }}
    const p = cur.page || {{}}, sec = [];
    sec.push(el('div', {{style:'display:flex;justify-content:space-between;align-items:center;margin-bottom:10px'}}, el('h2',{{style:'margin:0'}}, `${{cur.date}} ${{p.weekday||''}}`), el('span',{{class:'pill'}}, cur.frozen ? '已定稿封存' : '实时汇集')));
    if (p.techo && (p.techo.chapters||[]).length) {{
      sec.push(el('h3',null,'那一天手账'));
      if (p.techo.lead) sec.push(el('p',{{style:'font-weight:600;margin:0 0 10px'}}, p.techo.lead));
      for (const ch of p.techo.chapters) {{
        sec.push(el('div',{{style:'padding:8px 0;border-top:1px solid var(--line)'}}, el('div',{{class:'meta'}}, `${{ch.time||''}} ${{ch.title||''}}`), el('p',{{class:'prose'}}, ch.doing||''), ch.guess ? el('p',{{class:'prose',style:'color:var(--ink2);padding-left:10px;border-left:2px solid var(--accent);margin-top:6px'}}, '她猜：' + ch.guess) : null, ch.feedback?.note ? el('p',{{class:'prose',style:'margin-top:4px;font-weight:500'}}, '你的补记：' + ch.feedback.note) : null));
      }}
      if (p.techo.overall_guess) sec.push(el('p',{{class:'prose',style:'margin-top:8px;color:var(--ink2)'}}, p.techo.overall_guess));
    }}
    for (const j of (p.journal||[])) if (j.body) {{
      const [prose, qRaw] = String(j.body).split('\\n\\n---原话依据---\\n');
      sec.push(el('h3',null,'日记'), el('p',{{class:'prose'}}, prose.trim()));
      if (qRaw) sec.push(el('div',{{class:'meta',style:'margin-top:6px'}}, '原话依据：' + qRaw.split('\\n').filter(Boolean).join(' / ')));
    }}
    if ((p.words||[]).length) sec.push(el('h3',null,`那天说的话 (${{p.words.length}})`), el('ul',null, ...p.words.map(w => el('li',null, (w.at?`[${{w.at}}] `:'') + (w.text||'')))));
    if ((p.music?.top||[]).length) sec.push(el('h3',null,'常听的歌'), el('ul',null, ...p.music.top.map(s => el('li',null, `《${{s.title}}》${{s.artist?' — '+s.artist:''}} · ${{s.times}} 次`))));
    if ((p.places||[]).length || (p.schedule||[]).length) sec.push(el('h3',null,'足迹与日程'), el('ul',null, ...(p.places||[]).map(pl=>el('li',null,`📍 ${{pl.name}} ${{pl.arrived||''}}`)), ...(p.schedule||[]).map(sc=>el('li',null,`🗓 ${{sc.start_time||'全天'}} ${{sc.title}}`))));
    if ((p.events||[]).length || (p.made||[]).length) sec.push(el('h3',null,'经历与交付'), el('ul',null, ...(p.events||[]).map(e=>el('li',null,`★ ${{e.title}} ${{e.detail?'— '+e.detail:''}}`)), ...(p.made||[]).map(m=>el('li',null,`✓ [${{m.project||''}}] ${{m.title}}`))));
    if ((p.money?.items||[]).length) sec.push(el('h3',null,'个人花销'), el('ul',null, ...p.money.items.map(t=>el('li',null,`${{t.category||'日常'}} · ${{t.merchant||'记录'}}：${{t.amount}} ${{t.currency||'JPY'}}`))));
    stage.replaceChildren(el('article',{{class:'card'}}, ...sec));
  }} else if (mode === 'life') {{
    nav.replaceChildren();
    const evs = D.events.filter(match), jns = D.journal.filter(match);
    stage.replaceChildren(el('div',{{class:'card'}}, el('h2',null,'重要经历'), el('ul',null, ...evs.map(e=>el('li',null,`${{e.on_date||''}} · ${{e.title||''}} ${{e.detail?'— '+e.detail:''}}`)))), el('div',{{class:'card'}}, el('h2',null,'全部日记'), ...jns.map(j=>el('div',{{style:'padding:10px 0;border-top:1px solid var(--line)'}}, el('div',{{class:'meta'}}, j.on_date||''), el('p',{{class:'prose'}}, j.body||'')))));
  }} else if (mode === 'people') {{
    nav.replaceChildren();
    stage.replaceChildren(el('div',{{class:'card'}}, el('h2',null,'人物与往来'), el('ul',null, ...D.people.filter(match).map(p=>el('li',null,`${{p.name||''}} ${{p.relation?'('+p.relation+')':''}} ${{p.note?'— '+p.note:''}}`)))), el('div',{{class:'card'}}, el('h2',null,'约定'), el('ul',null, ...D.promises.filter(match).map(p=>el('li',null,`${{p.due_date||''}} · ${{p.person||''}}：${{p.what||''}} (${{p.status||''}})`)))));
  }} else {{
    nav.replaceChildren();
    stage.replaceChildren(el('div',{{class:'card'}}, el('h2',null,'个人生活流水'), el('ul',null, ...D.personal_transactions.filter(match).map(t=>el('li',null,`${{t.on_date}} · ${{t.category||'日常'}} · ${{t.merchant||'记录'}}：${{t.direction}} ${{t.amount}} ${{t.currency}} ${{t.note?'('+t.note+')':''}}`)))));
  }}
}}
document.getElementById('q').addEventListener('input', (e) => {{ kw = e.target.value.trim().toLowerCase(); render(); }});
render();
</script>
</body>
</html>
"""


async def _list_all_items(conn: asyncpg.Connection, col: Any, sealer: Sealer) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    offset = 0
    while True:
        batch = await domains.list_items(conn, col, sealer, limit=1000, offset=offset)
        out.extend(batch)
        if len(batch) < 1000:
            break
        offset += 1000
    return out


async def build_archive_zip(conn: asyncpg.Connection, sealer: Sealer, settings: Any, *, now_dt: datetime, nenrin: Any = None) -> tuple[str, bytes]:
    tz = day_page._tz(settings)
    loc = now_dt.astimezone(tz)
    today_d = daytalk.diary_date(loc)

    frozen_rows = await conn.fetch(
        """SELECT DISTINCT ON (on_date) on_date, version, frozen_at, payload, digest, counts,
                  (SELECT count(*) FROM day_pages dp2 WHERE dp2.on_date = day_pages.on_date) AS versions
           FROM day_pages
           ORDER BY on_date DESC, version DESC"""
    )
    days_by_iso: dict[str, dict[str, Any]] = {}
    for r in frozen_rows:
        item = day_page._row(r, sealer)
        days_by_iso[item["date"]] = {"frozen": True, **item}

    today_iso = today_d.isoformat()
    if today_iso not in days_by_iso:
        live = await day_page.view(conn, sealer, settings, today_d, now=loc, nenrin=nenrin)
        days_by_iso[today_iso] = live

    days_list = [days_by_iso[k] for k in sorted(days_by_iso.keys(), reverse=True)]
    journal_rows = await _list_all_items(conn, domains.COLLECTIONS["journal"], sealer)
    event_rows = await _list_all_items(conn, domains.COLLECTIONS["life_events"], sealer)
    people_rows = await _list_all_items(conn, domains.COLLECTIONS["people"], sealer)
    promise_rows = await _list_all_items(conn, domains.COLLECTIONS["promises"], sealer)
    goal_rows = await _list_all_items(conn, domains.COLLECTIONS["goals"], sealer)
    tx_rows = await conn.fetch(
        """SELECT on_date, direction, amount, currency, category, merchant, note, book, owner
           FROM transactions
           WHERE coalesce(nullif(book, ''), CASE WHEN coalesce(owner, '个人') = '个人' THEN '个人收支' ELSE '合伙卡牌' END) = '个人收支'
             AND coalesce(void_reason, '') = '' AND dup_of IS NULL
           ORDER BY on_date DESC, id DESC"""
    )
    tx_list = [
        {
            "on_date": r["on_date"].isoformat() if r["on_date"] else "",
            "direction": r["direction"] or "支出",
            "amount": day_page._num(r["amount"] or 0),
            "currency": r["currency"] or "JPY",
            "category": r["category"] or "",
            "merchant": r["merchant"] or "",
            "note": _open_maybe(sealer, r["note"]),
        }
        for r in tx_rows
    ]

    archive_obj = {
        "schema": 1,
        "exported_at": loc.isoformat(timespec="seconds"),
        "counts": {
            "days": len(days_list),
            "journal": len(journal_rows),
            "events": len(event_rows),
            "people": len(people_rows),
            "promises": len(promise_rows),
            "goals": len(goal_rows),
            "personal_transactions": len(tx_list),
        },
        "days": days_list,
        "journal": journal_rows,
        "events": event_rows,
        "people": people_rows,
        "promises": promise_rows,
        "goals": goal_rows,
        "personal_transactions": tx_list,
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("index.html", _reader_html(archive_obj))
        zf.writestr("data/archive.json", json.dumps(archive_obj, ensure_ascii=False, indent=2, default=str))
        for d_item in days_list:
            zf.writestr(f"days/{d_item['date']}.md", _day_markdown(d_item))
    filename = f"hakoniwa-archive-{today_d.strftime('%Y%m%d')}.zip"
    return filename, buf.getvalue()


def routes() -> list[Route]:
    owner = http_core.api("sealed", owner_only=True)

    @owner
    async def api_archive_export(request: Request, who: Any) -> Response:
        del request
        if getattr(who, "via", "") == "viewer":
            raise ScopeError("只读旁观不可导出个人归档包")
        st = http_core.state
        now_dt = http_core.now()
        async with st.pool.acquire() as conn:
            filename, raw_zip = await build_archive_zip(
                conn, st.sealer, st.settings, now_dt=now_dt, nenrin=getattr(st, "nenrin", None)
            )
        await http_core.audit(who, "archive_export", {}, {"bytes": len(raw_zip)})
        return Response(
            raw_zip,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    return [Route("/api/archive/export", api_archive_export, methods=["GET"])]
