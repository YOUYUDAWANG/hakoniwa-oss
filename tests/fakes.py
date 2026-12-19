"""假的年轮和假的中台，测试用。"""

from __future__ import annotations

from datetime import date, timedelta
import json
import re

import anyio
import httpx


def ent(eid, name, type_, **slots):
    """造一个图谱实体：slots 写成 槽位=值 或 槽位=(值, 指向的实体名, 实体类型, 实体 id)。"""
    cur = {}
    for slot, v in slots.items():
        slot = slot.replace("__", ".")
        if isinstance(v, tuple):
            value, entity, etype, eid2 = v
        else:
            value, entity, etype, eid2 = v, None, None, None
        cur.setdefault(slot, []).append({"value": value, "entity": entity, "entity_id": eid2, "entity_type": etype, "scope": "",
                                         "fact_id": 1, "evidence_date": "2026-11-05", "others": []})
    return {"id": eid, "name": name, "type": type_, "cur": cur}


GRAPH = [
    ent(1, "OCI", "machine", machine__role="跑服务"),
    ent(2, "年轮", "service", service__deployed_at=("OCI", "OCI", "machine", 1), service__endpoint="nenrin.example.com"),
    ent(3, "ComfyUI", "service", service__endpoint="comfy.example.com", service__alert="不提醒"),
    ent(4, "ChatGPT Team", "account", account__renews_on="2026-11-16", account__cost="25 USD/月"),
    ent(5, "CPA", "tool", service__endpoint="cpa.example.com"),  # 判定把服务记成了工具
    ent(6, "CPA", "service", service__deployed_at=("OCI", "OCI", "machine", 1)),  # 同名的另一个实体只记了部署位置
]
PROJECTS = [
    {"name": "年轮", "status": "active", "kind": "work", "private": False, "summary": "记忆", "facts": 10, "latest": (date.today() - timedelta(days=3)).isoformat()},
    {"name": "旧项目", "status": "active", "kind": "work", "private": False, "summary": "", "facts": 3, "latest": (date.today() - timedelta(days=60)).isoformat()},
    {"name": "用户画像与偏好", "status": "active", "kind": "person", "private": False, "summary": "", "facts": 90, "latest": (date.today() - timedelta(days=5)).isoformat()},
    {"name": "归档·历史", "status": "archived", "kind": "work", "private": False, "summary": "", "facts": 0, "latest": None},
]
NEXTS = [
    {"id": 11, "version": 1, "project": "年轮", "category": "next", "text": "待用户：确认域名到期", "evidence_date": "2026-11-01", "source_kind": "agent_report",
     "created_by": "claude-code-mac", "created_at": "2026-11-01T00:00:00+00:00", "expires_at": None, "durability": "dated"},
    {"id": 12, "version": 1, "project": "年轮", "category": "next", "text": "待 agent：补文档", "evidence_date": "2026-11-02", "source_kind": "agent_report",
     "created_by": "cursor", "created_at": "2026-11-02T00:00:00+00:00", "expires_at": None, "durability": "dated"},
]


class FakeNenrin:
    def __init__(self, graph=None, projects=None, nexts=None):
        self.graph = GRAPH if graph is None else graph
        self.projects = PROJECTS if projects is None else projects
        self.nexts = NEXTS if nexts is None else nexts
        self.writes: list[dict] = []
        self.calls: list[str] = []
        self.known_projects = {"年轮"}
        self.reads: list[tuple[str, dict]] = []
        self.changes: list[dict] = []
        self.facts_pool: list[dict] = [
            {"id": 31, "version": 1, "project": "用户画像与偏好", "category": "background", "text": "用户和华维是合伙人，2024 年在东京认识", "evidence_date": "2026-10-01",
             "source_kind": "user_decision", "created_by": "claude-code-mac", "embedding": [0.1]},
        ]
        self.kinds: dict[int, str] = {}
        self.enforce_quote = False
        self.down = False   # True：写年轮一律 503（测同步失败）
        self.identity: list[dict] = []   # context_for_task 返回的身份层
        self.profile: list[dict] = []    # 「用户画像与偏好」项目里的事实（/v1/facts?project=…）

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req.url.path)
        if self.down and req.url.path == "/mcp":
            return httpx.Response(503, json={"error": "down"})
        if req.headers.get("authorization") != "Bearer nr_test":
            return httpx.Response(401, json={"error": "unauthorized"})
        if req.url.path == "/v1/changes":
            after = int(req.url.params.get("after") or 0)
            limit = int(req.url.params.get("limit") or 200)
            page = self.changes[after:after + limit]
            return httpx.Response(200, json={"changes": page, "next": str(after + len(page)) if page else req.url.params.get("after"),
                                             "more": after + len(page) < len(self.changes)})
        if req.url.path == "/v1/projects":
            return httpx.Response(200, json={"projects": self.projects})
        if req.url.path == "/v1/facts":
            if proj := req.url.params.get("project"):
                return httpx.Response(200, json={"facts": [f for f in self.profile + self.nexts if f.get("project") == proj]})
            return httpx.Response(200, json={"facts": self.nexts})
        if req.url.path == "/v1/graph":
            types = (req.url.params.get("types") or "").split(",")
            return httpx.Response(200, json={"entities": [e for e in self.graph if not types[0] or e["type"] in types]})
        if req.url.path == "/mcp":
            params = json.loads(req.content)["params"]
            args = params["arguments"]
            if params["name"] != "write_fact":
                self.reads.append((params["name"], args))
                if params["name"] == "search_facts":
                    hits = [f for f in self.facts_pool if not args.get("query") or args["query"] in f["text"]]
                    return httpx.Response(200, json={"result": {"structuredContent": {"facts": hits}}})
                if params["name"] == "entity_view":
                    return httpx.Response(200, json={"result": {"isError": True, "content": [{"type": "text", "text": f"没有实体 {args['name']}"}]}})
                return httpx.Response(200, json={"result": {"structuredContent": {"projects": [], "facts": self.facts_pool, "identity": self.identity}}})
            self.writes.append(args)
            if self.enforce_quote and args.get("source_kind") == "user_decision":
                quote = str(args.get("source_quote") or "").strip()
                if not quote or len(quote) > 300:
                    return httpx.Response(200, json={"result": {"isError": True, "content": [{"type": "text", "text": "source_quote 必填且不超过 300 字"}]}})
            if args["project"] not in self.known_projects and not args.get("new_project"):
                return httpx.Response(200, json={"result": {"isError": True, "content": [{"type": "text", "text": "项目不存在，相近的有…。确实是新项目时传 new_project=true"}]}})
            self.known_projects.add(args["project"])
            if self.kinds.get(args.get("supersedes")) == "user_decision" and args.get("source_kind") != "user_decision":
                return httpx.Response(200, json={"result": {"isError": True, "content": [{"type": "text", "text": "用户决定只能被用户决定取代"}]}})
            fid = 100 + len(self.writes)
            self.kinds[fid] = args.get("source_kind")
            return httpx.Response(200, json={"result": {"structuredContent": {"fact": {"id": fid, "version": 1}}}})
        return httpx.Response(404)


class FakeHub:
    """tell 同一个 key 只记一次，和真中台一样。"""

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.told: dict[str, int] = {}
        self.cards: list[dict] = []
        self.rules: list[str] = ["管家派活"]   # 派活事件会被哪些规则接走；空 = 没人接

    async def handler(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content or b"{}")
        self.calls.append((req.method, req.url.path, body))
        if req.url.path == "/v1/cards/next":
            if self.cards:
                return httpx.Response(200, json={"card": self.cards.pop(0)})
            await anyio.sleep(0.2)
            return httpx.Response(200, json={"card": None})
        if req.url.path == "/v1/tell":
            if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", str(body.get("key") or "")) or not str(body.get("text") or "").strip():
                return httpx.Response(400, json={"error": "要有正确的 key 和 text，接单程序还要写 task，text 最多 20000 字"})   # 和真中台一样挑 key
            if body["key"] in self.told:
                return httpx.Response(200, json={"card": self.told[body["key"]], "duplicate": True})
            self.told[body["key"]] = 100 + len(self.told)
            return httpx.Response(200, json={"card": self.told[body["key"]], "duplicate": False})
        if req.url.path == "/v1/events":
            return httpx.Response(200, json={"event": 700 + len(self.posts("/v1/events")), "routed": self.rules})
        return httpx.Response(200, json={"changed": True})

    def posts(self, part: str) -> list[dict]:
        return [b for m, p, b in self.calls if m == "POST" and part in p]


# 定事卡（2026-11-10）：suggest / inquire 入库前程序会查「做了什么」和选项，测试里脚本化的模型带上这几样才算一张合格的卡
CARD = {"did": "查过了，情况属实", "options": [{"label": "照这样办", "does": "accept"}]}
ASK = {"did": "查过现有记录了"}


async def pull_feed(pool, nenrin_client, settings):
    """拉一轮年轮变更流（唯一的消费者 events.pull_nenrin，跟进和进料一起做）。原来测试里调 follow.follow_once。"""
    from hakoniwa import events
    from hakoniwa.seal import Sealer
    env = events.Env(pool, Sealer(settings.seal_key.get_secret_value()), settings, nenrin_client)
    return await events.pull_nenrin(env)
