"""东京圈地铁与主要铁道站序图及地下断档路径插值。

离线加载 hakoniwa/data/tokyo_rail.json（43 条东京 Metro / 都営 / JR / 主要私铁），
用于在 GPS 地下断档或结合 Apple Pay 进出站锚点时，还原经过车站的真实乘车折线。
"""

from __future__ import annotations

import heapq
import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

_DATA_PATH = Path(__file__).resolve().parent / "data" / "tokyo_rail.json"
_SAME_OP_TRANSFER_PENALTY_M = 600.0
_METRO_TOEI_TRANSFER_PENALTY_M = 4500.0
_CROSS_OP_TRANSFER_PENALTY_M = 6500.0
_TRANSFER_MAX_M = 450.0
_RAIL_CURVE_FACTOR = 1.08

_OP_PREFIXES: tuple[tuple[str, str, str], ...] = (
    ("東京メトロ", "metro", "東京メトロ"),
    ("都営", "toei", "都営地下鉄"),
    ("JR", "jr", "JR東日本"),
    ("京王", "keio", "京王電鉄"),
    ("小田急", "odakyu", "小田急電鉄"),
    ("東急", "tokyu", "東急電鉄"),
    ("西武", "seibu", "西武鉄道"),
    ("東武", "tobu", "東武鉄道"),
    ("つくばエクスプレス", "tx", "つくばエクスプレス"),
    ("東京モノレール", "monorail", "東京モノレール"),
)
_OP_LABELS: dict[str, str] = {op: label for _, op, label in _OP_PREFIXES}

# 2026 年东京圈主要铁道公司大人 IC 卡对キロ区間运价表（(营业公里上限, 日元)）
# 注：JR 东日本与西武铁道均已采用 2026-03-14 运价改定后标准（JR 首都圈并入干线 IC）。
_OP_IC_FARES: dict[str, tuple[tuple[int, int], ...]] = {
    "metro": ((6, 178), (11, 209), (19, 252), (27, 293), (999, 324)),
    "toei": ((4, 178), (9, 220), (15, 272), (21, 325), (27, 377), (999, 430)),
    "jr": (
        (3, 155), (6, 199), (10, 209), (15, 253), (20, 341), (25, 440),
        (30, 528), (35, 616), (40, 715), (45, 803), (50, 902),
        (60, 1045), (70, 1221), (80, 1397), (999, 1584),
    ),
    "keio": (
        (4, 140), (6, 160), (9, 188), (12, 219), (15, 251),
        (19, 282), (24, 314), (30, 355), (37, 397), (44, 429), (999, 460),
    ),
    "odakyu": (
        (3, 136), (6, 167), (9, 197), (13, 230), (17, 261),
        (21, 293), (26, 324), (31, 356), (36, 387), (41, 419), (46, 460), (999, 513),
    ),
    "tokyu": ((3, 126), (7, 157), (11, 199), (15, 230), (20, 261), (25, 293), (30, 324), (999, 356)),
    "seibu": (
        (4, 169), (8, 204), (12, 239), (16, 275), (20, 310),
        (24, 345), (28, 381), (32, 416), (36, 451), (40, 487), (999, 522),
    ),
    "tobu": (
        (4, 157), (7, 178), (10, 209), (15, 261), (20, 324),
        (25, 377), (30, 429), (35, 482), (40, 534), (999, 608),
    ),
    "tx": (
        (3, 168), (5, 210), (7, 252), (10, 294), (13, 336),
        (17, 378), (21, 420), (25, 472), (30, 524), (35, 577), (40, 629), (999, 734),
    ),
    "monorail": ((3, 160), (6, 210), (9, 300), (13, 410), (999, 519)),
}


def _line_operator(line_name: str) -> str:
    for prefix, op, _ in _OP_PREFIXES:
        if line_name.startswith(prefix):
            return op
    return "other"


def _ic_fare_for_op(op: str, raw_km: float, *, lines_used: set[str] | None = None) -> int:
    if op == "tokyu" and lines_used and lines_used == {"東急世田谷線"}:
        return 157
    table = _OP_IC_FARES.get(op) or _OP_IC_FARES["metro"]
    billable_km = max(1, math.ceil(max(0.1, raw_km) * _RAIL_CURVE_FACTOR))
    for upper_km, yen in table:
        if billable_km <= upper_km:
            return yen
    return table[-1][1]


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


@lru_cache(maxsize=1)
def _graph() -> tuple[list[dict[str, Any]], dict[int, list[tuple[int, float]]], dict[str, list[int]]]:
    """构建带换乘惩罚的车站图：节点为 (线路, 站名)，同站换乘附加惩罚。"""
    if not _DATA_PATH.exists():
        return [], {}, {}
    raw: dict[str, list[list[Any]]] = json.loads(_DATA_PATH.read_text(encoding="utf-8"))
    nodes: list[dict[str, Any]] = []
    adj: dict[int, list[tuple[int, float]]] = {}
    by_name: dict[str, list[int]] = {}

    for line_name, st_list in raw.items():
        prev_idx: int | None = None
        first_idx: int | None = None
        for row in st_list:
            name, lat, lon = str(row[0]), float(row[1]), float(row[2])
            idx = len(nodes)
            nodes.append({"id": idx, "line": line_name, "op": _line_operator(line_name), "name": name, "lat": lat, "lon": lon})
            adj[idx] = []
            by_name.setdefault(name, []).append(idx)
            if first_idx is None:
                first_idx = idx
            if prev_idx is not None:
                d = _haversine_m(nodes[prev_idx]["lat"], nodes[prev_idx]["lon"], lat, lon)
                adj[prev_idx].append((idx, d))
                adj[idx].append((prev_idx, d))
            prev_idx = idx
        # 环线闭合（山手线）
        if line_name == "JR山手線" and first_idx is not None and prev_idx is not None and first_idx != prev_idx:
            d = _haversine_m(nodes[prev_idx]["lat"], nodes[prev_idx]["lon"], nodes[first_idx]["lat"], nodes[first_idx]["lon"])
            adj[prev_idx].append((first_idx, d))
            adj[first_idx].append((prev_idx, d))

    # 同站名（以及东京主要异名同站换乘枢纽）建立换乘边
    alias_groups: tuple[tuple[str, ...], ...] = (
        ("東京", "大手町", "二重橋前"),
        ("淡路町", "小川町", "新御茶ノ水"),
        ("赤坂見附", "永田町"),
        ("溜池山王", "国会議事堂前"),
        ("春日", "後楽園"),
        ("日比谷", "有楽町"),
        ("霞ケ関", "桜田門"),
        ("新宿", "新宿西口", "西武新宿"),
        ("銀座", "東銀座", "銀座一丁目"),
        ("人形町", "水天宮前"),
        ("上野", "京成上野", "上野御徒町", "御徒町", "仲御徒町"),
        ("蔵前", "浅草橋"),
        ("大門", "浜松町"),
        ("三田", "田町"),
        ("新橋", "汐留"),
        ("日本橋", "三越前"),
    )

    def _link_group(idxs: list[int], max_m: float) -> None:
        if len(idxs) < 2:
            return
        for i in range(len(idxs)):
            for j in range(i + 1, len(idxs)):
                a, b = idxs[i], idxs[j]
                if a == b:
                    continue
                d = _haversine_m(nodes[a]["lat"], nodes[a]["lon"], nodes[b]["lat"], nodes[b]["lon"])
                if d <= max_m:
                    op_a, op_b = nodes[a]["op"], nodes[b]["op"]
                    if op_a == op_b:
                        pen = _SAME_OP_TRANSFER_PENALTY_M
                    elif {op_a, op_b} == {"metro", "toei"}:
                        pen = _METRO_TOEI_TRANSFER_PENALTY_M
                    else:
                        pen = _CROSS_OP_TRANSFER_PENALTY_M
                    w = d + pen
                    adj[a].append((b, w))
                    adj[b].append((a, w))

    for idxs in by_name.values():
        _link_group(idxs, _TRANSFER_MAX_M)
    for grp in alias_groups:
        merged: list[int] = []
        for sname in grp:
            merged.extend(by_name.get(sname) or ())
        _link_group(merged, max(_TRANSFER_MAX_M, 520.0))

    return nodes, adj, by_name


def nearest_station(lat: float, lon: float, *, max_m: float = 900.0) -> dict[str, Any] | None:
    """找距离给定经纬度最近的车站；超出 max_m 返回 None。"""
    nodes, _, _ = _graph()
    best: dict[str, Any] | None = None
    best_d = max_m
    for n in nodes:
        d = _haversine_m(lat, lon, n["lat"], n["lon"])
        if d <= best_d:
            best_d = d
            best = {"name": n["name"], "line": n["line"], "lat": n["lat"], "lon": n["lon"], "distance_m": round(d, 1)}
    return best


def _near_node_ids(lat: float, lon: float, max_m: float, k: int = 4) -> list[tuple[int, float]]:
    nodes, _, _ = _graph()
    hits: list[tuple[float, int]] = []
    for n in nodes:
        d = _haversine_m(lat, lon, n["lat"], n["lon"])
        if d <= max_m:
            hits.append((d, n["id"]))
    hits.sort()
    return [(nid, d) for d, nid in hits[:k]]


def find_rail_path(
    s_lat: float,
    s_lon: float,
    e_lat: float,
    e_lon: float,
    *,
    max_station_m: float = 900.0,
) -> dict[str, Any] | None:
    """给定起终点坐标，还原最合理的东京铁道/地铁经过站序折线。"""
    direct_m = _haversine_m(s_lat, s_lon, e_lat, e_lon)
    if direct_m < 650.0:
        return None
    starts = _near_node_ids(s_lat, s_lon, max_station_m, k=6)
    ends = _near_node_ids(e_lat, e_lon, max_station_m, k=6)
    if not starts or not ends:
        return None

    nodes, adj, _ = _graph()
    end_map = {nid: d for nid, d in ends}
    dist: dict[int, float] = {}
    prev: dict[int, int] = {}
    pq: list[tuple[float, int]] = []
    for nid, d in starts:
        dist[nid] = d
        heapq.heappush(pq, (d, nid))

    best_end: int | None = None
    best_total = float("inf")

    while pq:
        cost, u = heapq.heappop(pq)
        if cost > dist.get(u, float("inf")) or cost >= best_total:
            continue
        if u in end_map:
            total = cost + end_map[u]
            if total < best_total:
                best_total = total
                best_end = u
            # 不提前 continue：允许继续经由 u 探索更近的下一站 v（例如 u 距终点 850m，下一站 v 仅距 50m）
        for v, w in adj.get(u, ()):
            nc = cost + w
            if nc < dist.get(v, float("inf")) and nc < best_total:
                dist[v] = nc
                prev[v] = u
                heapq.heappush(pq, (nc, v))

    if best_end is None:
        return None

    chain: list[int] = []
    cur: int | None = best_end
    while cur is not None:
        chain.append(cur)
        cur = prev.get(cur)
    chain.reverse()

    # 去掉同一换乘站的重复站名节点
    points: list[dict[str, Any]] = []
    lines: list[str] = []
    for nid in chain:
        nd = nodes[nid]
        if nd["line"] not in lines:
            lines.append(nd["line"])
        if points and points[-1]["name"] == nd["name"]:
            continue
        points.append({"name": nd["name"], "line": nd["line"], "lat": nd["lat"], "lon": nd["lon"]})

    if len(points) < 2:
        return None

    return {
        "from_station": points[0]["name"],
        "to_station": points[-1]["name"],
        "lines": lines,
        "points": points,
    }


def estimate_fare(
    from_station: str = "",
    to_station: str = "",
    *,
    s_lat: float | None = None,
    s_lon: float | None = None,
    e_lat: float | None = None,
    e_lon: float | None = None,
    max_station_m: float = 700.0,
) -> dict[str, Any] | None:
    """按东京圈各铁道公司 2026 IC 对里程运价表，根据进出站（或坐标）估算单程 IC 车费。"""
    nodes, adj, by_name = _graph()
    if not nodes:
        return None

    s_name = (from_station or "").strip()
    if s_name not in by_name and s_lat is not None and s_lon is not None:
        hit = nearest_station(s_lat, s_lon, max_m=max_station_m)
        s_name = hit["name"] if hit else ""
    e_name = (to_station or "").strip()
    if e_name not in by_name and e_lat is not None and e_lon is not None:
        hit = nearest_station(e_lat, e_lon, max_m=max_station_m)
        e_name = hit["name"] if hit else ""

    if not s_name or not e_name or s_name == e_name:
        return None
    start_ids = by_name.get(s_name) or []
    end_set = set(by_name.get(e_name) or ())
    if not start_ids or not end_set:
        return None

    dist: dict[int, float] = {}
    prev: dict[int, int] = {}
    pq: list[tuple[float, int]] = []
    for nid in start_ids:
        dist[nid] = 0.0
        heapq.heappush(pq, (0.0, nid))

    best_end: int | None = None
    while pq:
        cost, u = heapq.heappop(pq)
        if cost > dist.get(u, float("inf")):
            continue
        if u in end_set:
            best_end = u
            break
        for v, w in adj.get(u, ()):
            nc = cost + w
            if nc < dist.get(v, float("inf")):
                dist[v] = nc
                prev[v] = u
                heapq.heappush(pq, (nc, v))

    if best_end is None:
        return None

    chain: list[int] = []
    cur: int | None = best_end
    while cur is not None:
        chain.append(cur)
        cur = prev.get(cur)
    chain.reverse()

    # 按连续同公司路段累计里程（跨公司分段计费；同公司站内换乘合并里程）
    legs: list[tuple[str, float, set[str]]] = []
    lines: list[str] = []
    for nid in chain:
        ln = nodes[nid]["line"]
        if not lines or lines[-1] != ln:
            lines.append(ln)
    for a, b in zip(chain, chain[1:]):
        na, nb = nodes[a], nodes[b]
        if na["line"] != nb["line"]:
            continue
        seg_km = _haversine_m(na["lat"], na["lon"], nb["lat"], nb["lon"]) / 1000.0
        if legs and legs[-1][0] == na["op"]:
            op0, km0, lns0 = legs[-1]
            lns0.add(na["line"])
            legs[-1] = (op0, km0 + seg_km, lns0)
        else:
            legs.append((na["op"], seg_km, {na["line"]}))

    if not legs:
        return None

    op_fares: list[tuple[str, int]] = []
    total_raw_km = 0.0
    for op, raw_km, lns in legs:
        total_raw_km += raw_km
        op_fares.append((op, _ic_fare_for_op(op, raw_km, lines_used=lns)))

    total_yen = sum(f for _, f in op_fares)
    ops_in_order: list[str] = []
    for op, _ in op_fares:
        if op not in ops_in_order:
            ops_in_order.append(op)

    # 東京メトロ ↔ 都営地下鉄 乗継割引（大人 70 円引き）
    discount = 0
    if "metro" in ops_in_order and "toei" in ops_in_order and len(op_fares) >= 2:
        discount = 70
        total_yen = max(178, total_yen - discount)

    return {
        "fare_yen": int(total_yen),
        "from_station": s_name,
        "to_station": e_name,
        "distance_km": round(total_raw_km * _RAIL_CURVE_FACTOR, 1),
        "operators": [_OP_LABELS.get(op, op) for op in ops_in_order],
        "lines": lines,
        "transfer_discount": discount,
    }
