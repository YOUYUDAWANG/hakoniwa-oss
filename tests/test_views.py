"""页面数据的拼装：纯函数，不要库。"""

from datetime import date

from hakoniwa import views

from fakes import GRAPH, NEXTS, PROJECTS

TODAY = date(2026, 11, 6)


def test_resources_put_services_on_machines_and_count_down_renewals():
    r = views.resources(GRAPH, TODAY)
    cloud_server = next(m for m in r["machines"] if m["name"] == "cloud_server")
    assert cloud_server["role"] == "跑服务" and cloud_server["services"] == ["年轮", "CPA"]
    assert {s["name"]: s["alert"] for s in r["services"]} == {"年轮": True, "ComfyUI": False, "CPA": True}
    cpa = next(s for s in r["services"] if s["name"] == "CPA")
    assert cpa["endpoints"] == ["cpa.example.com"] and cpa["deployed_at"] == ["cloud_server"]  # 回归：同名两个实体并成一行
    assert views.quiet_endpoints(GRAPH) == ["host_8.example.com"]
    acct = r["accounts"][0]
    assert acct["name"] == "ChatGPT Team" and acct["days_left"] == 10 and acct["monthly"] == {"amount": 25.0, "currency": "USD"}


def test_watch_targets_skip_alerts_only_when_every_user_opts_out():
    t = {x["value"]: x for x in views.watch_targets(GRAPH)}
    assert t["nenrin.example.com"]["alert"] and not t["host_8.example.com"]["alert"]
    assert t["cpa.example.com"]["services"] == ["CPA"]  # 回归：类型记成工具的服务也要盯


def test_projects_drop_person_and_archived_and_flag_waiting():
    items = views.nexts(NEXTS)
    assert [n["waiting"] for n in items] == [True, False]
    rows, archived = views.projects(PROJECTS, items, TODAY)
    assert archived == 1 and [p["name"] for p in rows] == ["年轮", "旧项目"]
    nenrin = rows[0]
    assert nenrin["nexts"] == 2 and nenrin["waiting"] == 1 and nenrin["days_quiet"] == 1
    assert rows[1]["days_quiet"] == 66


def test_cost_and_dates():
    assert views.monthly_cost("1200 円/年") == {"amount": 100.0, "currency": "JPY"}
    assert views.monthly_cost("免费") is None
    assert views.renew_date("2026-02-30") is None
    assert views.norm(" ＣｏｍｆｙＵＩ ") == "comfyui"


def test_waiting_only_counts_what_is_still_his_to_decide():
    """已经定过的事、引用界面名字的「等你定」不算等他定（2026-11-22：30 条里 6 条是这样误数的）。"""
    rx = views._waiting_re("")
    waiting = ["待用户：看产物清单", "还等用户拿主意：重商品的运费", "仍待店主决定：推送出站", "需要用户本人登录", "待你点头"]
    settled = ["2026-11-17 用户决定不把签证寄托在这家公司", "按用户确认提交了两单", "密钥由用户填在 .env",
               "看法：新空间顶栏「等你定」或台面主卡片", "新的失败卡是否不再出现在中台「等你」里", "用户确认 11-14 他在场"]
    assert all(rx.search(t) for t in waiting)
    assert not any(rx.search(t) for t in settled)
