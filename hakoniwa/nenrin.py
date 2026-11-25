"""年轮的客户端。「人生」只经年轮的公开接口读写：HTTP 读（项目、图谱、事实、变更流），MCP 写（write_fact）。
不碰年轮的库，年轮也不知道「人生」存在。「人生」在年轮里是 local 类客户端 hakoniwa（读写，不带封存）。"""

from __future__ import annotations

import json
from typing import Any

import httpx

from .config import Settings


class NenrinError(Exception):
    pass


class NenrinClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.http = httpx.AsyncClient(base_url=settings.nenrin_url.rstrip("/"), timeout=httpx.Timeout(20.0, connect=5.0), transport=transport,
                                      headers={"Authorization": f"Bearer {settings.nenrin_key.get_secret_value()}", "User-Agent": "alife"})

    async def aclose(self) -> None:
        await self.http.aclose()

    async def _get(self, path: str, **params: Any) -> dict[str, Any]:
        try:
            r = await self.http.get(path, params={k: v for k, v in params.items() if v is not None})
        except httpx.HTTPError as exc:
            raise NenrinError(f"年轮连不上：{type(exc).__name__}") from exc
        if r.status_code >= 400:
            raise NenrinError(f"年轮返回 {r.status_code}：{r.text[:200]}")
        return r.json()

    async def projects(self) -> list[dict[str, Any]]:
        return (await self._get("/v1/projects"))["projects"]

    async def facts(self, categories: list[str] | None = None, project: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        return (await self._get("/v1/facts", categories=",".join(categories) if categories else None, project=project, limit=limit))["facts"]

    async def graph(self, types: list[str] | None = None, slots: list[str] | None = None) -> list[dict[str, Any]]:
        return (await self._get("/v1/graph", types=",".join(types) if types else None, slots=",".join(slots) if slots else None))["entities"]

    async def changes(self, after: str | None = None, limit: int = 200) -> dict[str, Any]:
        return await self._get("/v1/changes", after=after, limit=limit)

    async def project_pulse(self, *, days: int = 14, limit: int = 30, include_pending: bool = True) -> dict[str, Any]:
        return await self._get(
            "/v1/project-pulse",
            days=int(days),
            limit=int(limit),
            include_pending="true" if include_pending else "false",
        )

    async def call_tool(self, tool: str, /, **arguments: Any) -> dict[str, Any]:
        """经 MCP 调年轮的一个工具（write_fact、search_facts、context_for_task、list_project、entity_view）。
        年轮拒绝时（查重、槽位冲突、格式、找不到项目）把它的原话抛出来，调用方决定怎么办。"""
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {k: v for k, v in arguments.items() if v is not None}}}
        try:
            r = await self.http.post("/mcp", json=body, headers={"Accept": "application/json, text/event-stream"})
        except httpx.HTTPError as exc:
            raise NenrinError(f"年轮连不上：{type(exc).__name__}") from exc
        if r.status_code >= 400:
            raise NenrinError(f"年轮返回 {r.status_code}：{r.text[:200]}")
        data = r.json()
        res = data.get("result") or {}
        texts = [c.get("text", "") for c in res.get("content", []) if c.get("type") == "text"]
        if data.get("error") or res.get("isError"):
            raise NenrinError("\n".join(texts) or str(data.get("error")))
        if res.get("structuredContent") is not None:
            return res["structuredContent"]
        try:
            return json.loads(texts[0]) if texts else {}
        except ValueError:
            return {"text": "\n".join(texts)}

    async def write_fact(self, **arguments: Any) -> dict[str, Any]:
        return await self.call_tool("write_fact", **arguments)
