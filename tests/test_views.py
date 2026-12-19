"""页面数据的拼装：纯函数，不要库。"""

from datetime import date

from hakoniwa import views

from fakes import GRAPH, NEXTS, PROJECTS

TODAY = date(2026, 11, 6)


def test_resources_put_services_on_machines_and_count_down_renewals():
    r = views.resources(GRAPH, TODAY)
    oci = next(m for m in r["machines"] if m["name"] == "OCI")
    assert oci["role"] == "跑服务" and oci["services"] == ["年轮", "CPA"]
    assert {s["name"]: s["alert"] for s in r["services"]} == {"年轮": True, "ComfyUI": False, "CPA": True}
    cpa = next(s for s in r["services"] if s["name"] == "CPA")
    assert cpa["endpoints"] == ["cpa.example.com"] and cpa["deployed_at"] == ["OCI"]  # 回归：同名两个实体并成一行
    assert views.quiet_endpoints(GRAPH) == ["comfy.example.com"]
    acct = r["accounts"][0]
    assert acct["name"] == "ChatGPT Team" and acct["days_left"] == 10 and acct["monthly"] == {"amount": 25.0, "currency": "USD"}


def test_watch_targets_skip_alerts_only_when_every_user_opts_out():
    t = {x["value"]: x for x in views.watch_targets(GRAPH)}
    assert t["nenrin.example.com"]["alert"] and not t["comfy.example.com"]["alert"]
    assert t["cpa.example.com"]["services"] == ["CPA"]  # 回归：类型记成工具的服务也要盯


def test_projects_drop_person_and_archived_and_flag_waiting():
    items = views.nexts(NEXTS)
    assert [n["waiting"] for n in items] == [True, False]
    rows, archived = views.projects(PROJECTS, items, date.today())
    assert archived == 1 and [p["name"] for p in rows] == ["年轮", "旧项目"]
    nenrin = rows[0]
    assert nenrin["nexts"] == 2 and nenrin["waiting"] == 1 and nenrin["days_quiet"] == 3
    assert rows[1]["days_quiet"] == 60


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


def test_endpoint_host_extracts_exact_host_without_substring_or_path_confusion():
    assert views.endpoint_host("asr.example.com") == "asr.example.com"
    assert views.endpoint_host("asr.example.com/healthz") == "asr.example.com"
    assert views.endpoint_host("https://asr.example.com:7998/v1/audio?x=1") == "asr.example.com"
    assert views.endpoint_host("asr.example.com. （旧公网）") == "asr.example.com"
    assert views.endpoint_host("127.0.0.1:7998") == "127.0.0.1"
    assert views.endpoint_host("sub.asr.example.com") == "sub.asr.example.com"
    assert views.endpoint_host("myasr.example.com") == "myasr.example.com"
    assert views.endpoint_host("https://hakoniwa.example.com/asr.example.com") == "hakoniwa.example.com"
    assert views.endpoint_host("https://asr.example.com@hakoniwa.example.com/") == "hakoniwa.example.com"
    assert views.endpoint_host("asr.example.com/cb?u=https://other.example") == "asr.example.com"
    assert views.endpoint_host("https://[invalid-v6/health") is None
    assert views.endpoint_host("/dav/fanear") is None
    assert views.endpoint_host("//asr.example.com") is None
    assert views.endpoint_host("") is None


def test_watch_targets_quiet_exact_host_keeps_private_peers_and_resources():
    def multi(eid, name, endpoints):
        return {
            "id": eid,
            "name": name,
            "type": "service",
            "cur": {
                "service.endpoint": [
                    {"value": ep, "entity": None, "entity_id": None, "entity_type": None,
                     "scope": "", "fact_id": eid, "evidence_date": "2026-12-04", "others": []}
                    for ep in endpoints
                ],
            },
        }

    graph = [
        multi(101, "moss-asr", ["asr.example.com", "asr.example.com/healthz", "https://asr.example.com/", "127.0.0.1:7998"]),
        multi(102, "MOSS", ["127.0.0.1:7998"]),
        multi(103, "箱庭", ["hakoniwa.example.com", "https://hakoniwa.example.com/asr.example.com"]),
        multi(104, "子域对照", ["sub.asr.example.com", "myasr.example.com", "example.com"]),
    ]

    targets = {x["value"]: x for x in views.watch_targets(graph)}
    assert not targets["asr.example.com"]["alert"]
    assert not targets["asr.example.com/healthz"]["alert"]
    assert not targets["https://asr.example.com/"]["alert"]
    assert targets["127.0.0.1:7998"]["alert"]
    assert targets["hakoniwa.example.com"]["alert"]
    assert targets["https://hakoniwa.example.com/asr.example.com"]["alert"]
    assert targets["sub.asr.example.com"]["alert"]
    assert targets["myasr.example.com"]["alert"]
    assert targets["example.com"]["alert"]

    quiet = set(views.quiet_endpoints(graph))
    assert quiet == {"asr.example.com", "asr.example.com/healthz", "https://asr.example.com/"}

    # 资源页仍保留完整实体、内网地址与正常告警标识，不把整个服务静音；手动探活地址解析也不受影响
    from hakoniwa import probe as probing
    assert probing.probe_url("asr.example.com") == "https://asr.example.com"
    assert probing.probe_url("asr.example.com/healthz") == "https://asr.example.com/healthz"
    res = views.resources(graph, TODAY)
    moss = next(s for s in res["services"] if s["name"] == "moss-asr")
    assert moss["alert"] is True
    assert "127.0.0.1:7998" in moss["endpoints"] and "asr.example.com" in moss["endpoints"]

    # 可逆：清空静音主机后全部恢复告警；非法通配/路径规则不误伤任何地址
    restored = {x["value"]: x for x in views.watch_targets(graph, quiet_hosts="")}
    assert restored["asr.example.com"]["alert"] and restored["asr.example.com/healthz"]["alert"]
    ignored = {x["value"]: x for x in views.watch_targets(graph, quiet_hosts="*.example.com, /asr.example.com, example.com:443")}
    assert all(t["alert"] for t in ignored.values())
