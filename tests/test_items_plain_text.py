"""等你定里的提案文字不该是一串 \\uXXXX 转义码（docs/ux-ledger.md U31）。

线上见过：一条提醒的「我做了什么」「为什么提」显示成一串 "\\u4fe1\\u5df2…"。
她那头把一段话又 JSON 编码了一次才传进来，items.create 原样存了。现在落库和读出都还原成字。"""

from __future__ import annotations

import base64
import json
import os
from datetime import date, datetime, timezone

from hakoniwa import confirm_cards as items
from hakoniwa.seal import Sealer


def test_plain_text_unwraps_double_encoded_strings():
    said = "信用卡还款日写进日程"
    assert items.plain_text(json.dumps(said)) == said                      # 整段是一个 JSON 字符串
    assert items.plain_text(json.dumps(said)[1:-1]) == said                # 没带引号、满是 \uXXXX
    long = json.dumps("信用卡还款日写进日程，上期已经对过" * 3)
    assert items.plain_text(long[:200]).startswith("信用卡还款日写进日程")  # 存的时候截在一串转义中间（did 只留 200 字符）
    assert "\\u" not in items.plain_text(long[:197])
    for keep in ("正常的一句话", '他说"好"', "路径 C:\\users\\x", "", "\\u00"):
        assert items.plain_text(keep) == keep                              # 普通文字原样不动


def test_item_output_reads_old_rows_as_text():
    sealer = Sealer(base64.b64encode(os.urandom(32)).decode())
    enc = json.dumps("上期已经对过")
    row = {
        "id": 1, "run_id": None, "key": "k", "mode": "suggested", "kind": "提醒", "title": sealer.seal("还款提醒"),
        "basis": None, "why": sealer.seal(json.dumps("信用卡还款日写进日程")), "action": sealer.seal("{}"), "undo": sealer.seal("{}"),
        "status": "open", "snooze_until": None, "result": "", "created_at": datetime.now(timezone.utc), "decided_at": None,
        "decided_by": None, "exec": {}, "declined": [], "detail": "", "reworded": 0, "did": sealer.seal(enc),
        "evidence": sealer.seal(json.dumps([{"label": "依据", "text": json.dumps("账单里写着")}])), "choices": "", "recommend": None,
        "due": None, "concern_key": "", "reject_reason": None,
    }
    out = items._out(row, sealer, date.today())
    assert out["why"] == "信用卡还款日写进日程"
    assert out["did"] == "上期已经对过"
    assert out["evidence"][0]["text"] == "账单里写着"
