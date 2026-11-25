"""采集器：各平台输出的解析（不留启动参数、IP、仓库地址里的账号）、写库时标出不见了的、和年轮登记对照、批量登记。"""

from __future__ import annotations

import argparse
import io
import json
import subprocess
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest

from hakoniwa import db
from hakoniwa import inventory as inv

LINUX_OUT = """@@host
name=cloud_server-box
os=Oracle Linux Server 9.8
cpus=4
mem=24000000000
disk_total=196000000000
disk_used=140000000000
uptime=86400
@@system_units
Id=nenrin.service
FragmentPath=/etc/systemd/system/nenrin.service
ActiveState=active
SubState=running
Description=Nenrin memory service

Id=sshd.service
FragmentPath=/usr/lib/systemd/system/sshd.service
ActiveState=active
SubState=running
Description=OpenSSH

@@user_units
Id=hakoniwa.service
FragmentPath=/srv/app/.config/systemd/user/hakoniwa.service
ActiveState=active
SubState=running
Description=箱庭

Id=3c81ff837beb7dc5214f1420d576ab3dd339bb7d66590d5319259da16a48e1b3-6d.timer
FragmentPath=/run/user/1000/systemd/transient/x.timer
ActiveState=active
SubState=waiting
Description=/usr/bin/podman healthcheck run

@@containers
nenrin-pg|docker.io/pgvector/pgvector:pg16|running|Up 9 days (healthy)|127.0.0.1:5433->5432/tcp
@@listen
127.0.0.1:8890|users:(("hakoniwa-server",pid=1,fd=6))
0.0.0.0:443|users:(("x-ui",pid=2,fd=3))
@@tunnel
##file /etc/cloudflared/config.yml
tunnel: c2552ed2
credentials-file: /etc/cloudflared/c2552ed2.json
ingress:
  - hostname: hakoniwa.example.org
    service: http://127.0.0.1:8890
  - hostname: hakoniwa.example.org
    service: http://127.0.0.1:9999
  - service: http_status:404
@@end
"""


def test_parse_linux_keeps_only_own_units_and_names():
    items = inv.parse_linux(LINUX_OUT)
    by = {(i["kind"], i["name"]) for i in items}
    assert ("service", "nenrin") in by and ("service", "hakoniwa") in by and ("service", "sshd") not in by  # 系统自带的不列
    assert not any(i["kind"] == "timer" for i in items)  # podman 健康检查这种临时定时器不列
    m = next(i for i in items if i["kind"] == "machine")["detail"]
    assert m["mem_gb"] == 22.4 and m["uptime_days"] == 1.0
    routes = [i for i in items if i["kind"] == "route"]
    assert [(r["name"], r["detail"]["service"]) for r in routes] == [("hakoniwa.example.org", "http://127.0.0.1:8890")]  # 同一个域名只记一次，凭据文件不记
    ports = {i["detail"]["port"]: i["detail"] for i in items if i["kind"] == "port"}
    assert ports[8890] == {"port": 8890, "process": "hakoniwa-server", "bind": "本机"} and ports[443]["bind"] == "所有网卡"
    assert "127.0.0.1" not in json.dumps([i for i in items if i["kind"] == "port"])  # 端口只记本机/所有网卡，不记地址


def test_parse_macos_and_windows_and_clean_remote():
    mac = inv.parse_macos("""@@host
name=MacBook
alias=🐝
mem=34359738368
@@agents
user|com.nenrin.judge|python3
user|com.google.keystone.agent|GoogleSoftwareUpdateAgent
@@loaded
123|0|com.nenrin.judge
@@repos
hakoniwa|https://user:ghp_secret@example.com/example_org/hakoniwa.git|2026-11-06T07:00:00+09:00|2|main
@@end
""")
    svc = {i["name"]: i["detail"] for i in mac if i["kind"] == "service"}
    assert svc["com.nenrin.judge"]["state"] == "running" and svc["com.google.keystone.agent"]["vendor"] is True
    repo = next(i for i in mac if i["kind"] == "repo")["detail"]
    assert repo["remote"] == "https://github.com/example_org/hakoniwa.git" and repo["dirty_files"] == 2  # 地址里的 token 去掉
    win = inv.parse_windows('#< CLIXML\r\n{"host":{"name":"HOME","os":"Windows 11","cpu":"Ryzen  ","mem":34000000000},"gpus":[{"name":"RTX 5070 Ti"}],'
                            '"disks":[{"id":"C:","size":1000000000000,"free":250000000000}],"services":[{"name":"Tailscale","display":"Tailscale"}],"tasks":[],"listen":[{"port":8188,"addr":"0.0.0.0","proc":"python"}]}')
    m = next(i for i in win if i["kind"] == "machine")["detail"]
    assert m["gpus"] == ["RTX 5070 Ti"] and m["disk_total_gb"] == 931.3 and m["chip"] == "Ryzen"
    assert [p["detail"]["bind"] for p in win if p["kind"] == "port"] == ["所有网卡"]
    prov = {p["name"]: p["detail"]["models"] for p in inv.parse_models(["claude-opus-5-5", "gpt-6.1-sol", "gpt-image-2", "gcp-gemini-3-flash", "gemini-4-argon", "grok-4.6", "trae-glm-5"])}
    assert prov == {"Anthropic Claude": 1, "OpenAI GPT": 1, "OpenAI 图像": 1, "Google Cloud（Gemini）": 1, "Google Gemini": 1, "xAI Grok": 1, "Trae（字节）": 1}


@pytest.mark.asyncio(loop_scope="session")
async def test_ingest_marks_missing_and_failures_keep_the_list(pool, clean):
    t0 = datetime.now(timezone.utc) - timedelta(hours=3)
    items = inv.parse_linux(LINUX_OUT)
    async with pool.acquire() as c:
        n = await inv.ingest(c, _batch("cloud_server", t0, items))
        assert n["service"] == 2 and n["gone"] == 0 and n["missing"] == 0
        n = await inv.ingest(c, _batch("cloud_server", t0 + timedelta(minutes=30), [i for i in items if i["name"] != "nenrin"]))
        assert n["missing"] == 1 and n["gone"] == 0  # 一次没看到先待确认
        await inv.ingest(c, {"source": "cloud_server", "via": "本机", "collected_at": (t0 + timedelta(hours=1)).isoformat(), "error": "ssh 连不上", "items": []})
        snap = await inv.snapshot(c)
    assert snap["runs"]["cloud_server"]["ok"] is False and "ssh" in snap["runs"]["cloud_server"]["error"]
    assert "hakoniwa" in {x["name"] for x in snap["items"]["cloud_server"]["service"]}  # 一次没采到不清空
    assert [g["name"] for g in snap["missing"]] == ["nenrin"] and snap["gone"] == []
    marked = inv.mark_registered(snap, [{"name": "箱庭", "endpoints": ["https://hakoniwa.example.org/"]}])
    assert marked["items"]["cloud_server"]["route"][0]["registered"] == "箱庭" and marked["unregistered_routes"] == []
    marked = inv.mark_registered(await _snap(pool), [])
    assert [m["hostname"] for m in marked["unregistered_routes"]] == ["hakoniwa.example.org"]


async def _snap(pool):
    async with pool.acquire() as c:
        return await inv.snapshot(c)


def _ok(platform):
    return {p: {"ok": True} for p in inv.PARTS[platform]}


def _batch(source, at, items, parts="full", **kw):
    """一批采集结果。parts="full" 是各分区都采全；None 是旧版采集器（没有分区状态）；dict 按给的来。"""
    b = {"source": source, "via": "本机", "collected_at": at.isoformat(), "items": items, **kw}
    if parts == "full":
        b["partitions"] = _ok(inv.SOURCES[source][0])
    elif parts is not None:
        b["partitions"] = parts
    return b


def _script(text, fail=None):
    """把样例改成新脚本的输出：每段末尾补 @@ok；fail 里的段换成 @@fail 原因，内容清空。"""
    fail = fail or {}
    out, cur = [], None
    for ln in text.splitlines():
        if ln.startswith("@@"):
            if cur:
                out.append(f"@@fail {fail[cur]}" if cur in fail else "@@ok")
            cur = None if ln == "@@end" else ln[2:]
            out.append(ln)
        elif cur not in fail:
            out.append(ln)
    return "\n".join(out) + "\n"


def test_script_reports_failed_sections_instead_of_empty():
    """回归：子命令出错被 2>/dev/null 吞掉，最后照样 @@end，看起来就像「没有容器」「没有域名」。"""
    out = subprocess.run(["bash", "-s"], input=inv.SH_SEC + r"""
p_bad() { echo "half|line"; echo "Error: 连不上 podman 10.0.0.7:8080" >&2; return 125; }
p_quiet() { return 3; }
p_reads() { read -r x; echo "x=$x"; }
sec host true
sec containers p_bad
sec tunnel p_quiet
sec system_units p_reads
echo "@@end"
""", capture_output=True, text=True, timeout=20).stdout
    parts = inv.script_parts("linux", out)
    assert parts["host"] == {"ok": True}
    assert parts["containers"] == {"ok": False, "error": "Error: 连不上 podman <IP>:8080"}  # 原因里不留 IP
    assert parts["tunnel"] == {"ok": False, "error": "退出码 3"}
    assert parts["listen"] == {"ok": False, "error": "脚本没报告这个分区"}  # 没报告的也算没采到
    assert "x=\n" in out and "@@end" in out  # 分区里的命令读不到后面的脚本（脚本是从标准输入喂进去的）
    for script in (inv.LINUX, inv.MACOS):
        assert subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True).returncode == 0  # 语法对（macOS 自带的 bash 3.2 也行）


def test_linux_script_reports_real_command_failures(tmp_path):
    """真脚本、假命令：用户级 systemd 连不上、podman 出错、没有免密 sudo 时，这几段报失败，系统服务照样采到。"""
    stubs = r"""
hostname() { echo cloud_server-box; }
uname() { echo Linux; }
nproc() { echo 4; }
df() { printf 'Filesystem 1-blocks Used\n/dev/sda 100 40\n'; }
systemctl() {
  if [ "$1" = "--user" ]; then echo "Failed to connect to bus: No medium found" >&2; return 1; fi
  case "$1" in
    list-units) echo "nenrin.service loaded active running Nenrin";;
    show) printf 'Id=nenrin.service\nFragmentPath=/etc/systemd/system/nenrin.service\nActiveState=active\nSubState=running\nDescription=Nenrin\n';;
  esac
}
podman() { echo "Error: cannot connect to Podman socket" >&2; return 125; }
sudo() { echo "sudo: a password is required" >&2; return 1; }
"""
    out = subprocess.run(["bash", "-s"], input=stubs + inv.LINUX, capture_output=True, text=True, timeout=30, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}).stdout
    parts = inv.script_parts("linux", out)
    assert parts["system_units"] == {"ok": True} and parts["host"] == {"ok": True}
    assert parts["user_units"] == {"ok": False, "error": "Failed to connect to bus: No medium found"}
    assert parts["containers"] == {"ok": False, "error": "Error: cannot connect to Podman socket"}
    assert parts["listen"] == {"ok": False, "error": "没有免密 sudo，看不全进程名"}
    assert [i["name"] for i in inv.parse_linux(out) if i["kind"] == "service"] == ["nenrin"]


def test_partitions_cover_every_item():
    """每条清单都归到本平台报告的某个分区，不然它永远不会被判断缺失。"""
    win = '{"host":{"name":"HOME"},"services":[{"name":"Tailscale"}],"tasks":[{"name":"t","path":"\\\\"}],"listen":[{"port":1,"proc":"p"}],' \
          '"parts":{"host":{"ok":true},"services":{"ok":false,"error":"拒绝访问"},"tasks":{"ok":true}}}'
    mac = _script("@@host\nname=m\n@@agents\nuser|com.x|x\n@@loaded\n1|0|com.x\n@@brew\nnginx|started\n@@containers\nc|img|running|Up|\n"
                  "@@listen\n*:80|nginx\n@@tunnel\n##file a.yml\n  - hostname: a.example.com\n    service: http://localhost:80\n@@repos\nr|||0|main\n@@end\n",
                  fail={"loaded": "launchctl 出错"})
    for platform, items in (("linux", inv.parse_linux(LINUX_OUT)), ("macos", inv.parse_macos(mac)), ("windows", inv.parse_windows(win))):
        assert {inv.partition_of(platform, i["kind"], i["key"]) for i in items} <= set(inv.PARTS[platform]), platform
    assert inv.script_parts("macos", mac)["launchd"] == {"ok": False, "error": "launchctl 出错"}  # 两段拼成一个分区，有一段错就算没采全
    assert inv.windows_parts(win) == {"host": {"ok": True}, "services": {"ok": False, "error": "拒绝访问"}, "tasks": {"ok": True},
                                      "listen": {"ok": False, "error": "脚本没报告这个分区"}}


@pytest.mark.asyncio(loop_scope="session")
async def test_failed_partitions_keep_their_items(pool, clean, monkeypatch):
    """回归：podman 出错、隧道配置没权限读时主机信息照样采到，整批算成功，已有的容器和域名一次就被标成消失。"""
    outs = iter([_script(LINUX_OUT), _script(LINUX_OUT, fail={"containers": "Error: cannot connect to Podman", "tunnel": "读不了 /etc/cloudflared（要免密 sudo）"})])

    async def fake_run(cmd, stdin=None, timeout=90):
        return next(outs)
    monkeypatch.setattr(inv, "_run", fake_run)
    async with pool.acquire() as c:
        first = await inv.collect("cloud_server", {"cloud_server"})
        await inv.ingest(c, first)
        second = await inv.collect("cloud_server", {"cloud_server"})
        n = await inv.ingest(c, second)
        snap = await inv.snapshot(c)
        rows = {r["kind"]: r for r in await c.fetch("SELECT kind, last_seen, missing_since, gone_at FROM inventory WHERE kind IN ('container', 'route')")}
    assert second["partitions"]["containers"] == {"ok": False, "error": "Error: cannot connect to Podman"}
    assert n["gone"] == 0 and n["missing"] == 0 and n["skipped"] == ["containers", "tunnel", "secrets"]  # 样例是旧版脚本的输出，没有密钥这一段：算没采到
    assert [x["name"] for x in snap["items"]["cloud_server"]["container"]] == ["nenrin-pg"] and [x["name"] for x in snap["items"]["cloud_server"]["route"]] == ["hakoniwa.example.org"]
    assert rows["container"]["last_seen"] == datetime.fromisoformat(first["collected_at"])  # 最后一次真看到的时间留着
    assert rows["container"]["missing_since"] is None and rows["route"]["gone_at"] is None
    assert snap["runs"]["cloud_server"]["partitions"]["tunnel"] == {"ok": False, "error": "缺少读取权限（要免密 sudo）", "raw": "读不了 /etc/cloudflared（要免密 sudo）"}
    assert snap["runs"]["cloud_server"]["partitions"]["containers"]["error"] == "Podman 没开"
    assert snap["missing"] == [] and snap["gone"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_gone_only_after_two_complete_misses(pool, clean):
    """回归：一次完整采集没看到就标 gone_at。现在先待确认，连续两次完整采到这个分区都没看到才算消失；中间没采全的那次不算。"""
    t0 = datetime.now(timezone.utc) - timedelta(hours=3)
    items = inv.parse_linux(LINUX_OUT)
    rest = [i for i in items if i["name"] != "nenrin"]
    units_failed = _ok("linux") | {"system_units": {"ok": False, "error": "Failed to connect to bus"}}
    async with pool.acquire() as c:
        await inv.ingest(c, _batch("cloud_server", t0, items))
        n1 = await inv.ingest(c, _batch("cloud_server", t0 + timedelta(minutes=30), rest))
        s1 = await inv.snapshot(c)
        n2 = await inv.ingest(c, _batch("cloud_server", t0 + timedelta(minutes=60), rest, units_failed))
        n3 = await inv.ingest(c, _batch("cloud_server", t0 + timedelta(minutes=90), rest))
        s3 = await inv.snapshot(c)
        n4 = await inv.ingest(c, _batch("cloud_server", t0 + timedelta(minutes=120), items))
        s4 = await inv.snapshot(c)
    assert (n1["missing"], n1["gone"]) == (1, 0)
    pending = next(x for x in s1["items"]["cloud_server"]["service"] if x["name"] == "nenrin")
    assert pending["missing_since"] == (t0 + timedelta(minutes=30)).isoformat() and pending["last_seen"] == t0.isoformat()
    assert [m["name"] for m in s1["missing"]] == ["nenrin"] and s1["gone"] == []
    assert (n2["missing"], n2["gone"]) == (0, 0)  # 系统服务这次没采全：不算第二次
    assert (n3["missing"], n3["gone"]) == (0, 1)
    assert "nenrin" not in {x["name"] for x in s3["items"]["cloud_server"]["service"]} and [g["name"] for g in s3["gone"]] == ["nenrin"] and s3["missing"] == []
    assert s3["gone"][0]["last_seen"] == t0.isoformat()
    assert n4["gone"] == 0 and s4["gone"] == [] and next(x for x in s4["items"]["cloud_server"]["service"] if x["name"] == "nenrin")["missing_since"] is None  # 又看到了就回来


@pytest.mark.asyncio(loop_scope="session")
async def test_older_batch_cannot_change_state(pool, clean):
    """回归：延迟到达的旧批次照样写库：last_seen 倒退、刚不见的被救回来、采集记录被改回旧的。重发同一批也会多记一次缺失。"""
    t0 = datetime.now(timezone.utc) - timedelta(hours=3)
    items = inv.parse_linux(LINUX_OUT)
    rest = [i for i in items if i["name"] != "nenrin"]
    async with pool.acquire() as c:
        await inv.ingest(c, _batch("cloud_server", t0, items))
        await inv.ingest(c, _batch("cloud_server", t0 + timedelta(minutes=60), rest))
        late = await inv.ingest(c, _batch("cloud_server", t0 + timedelta(minutes=30), items))
        again = await inv.ingest(c, _batch("cloud_server", t0 + timedelta(minutes=60), rest))
        late_err = await inv.ingest(c, {"source": "cloud_server", "via": "本机", "collected_at": (t0 + timedelta(minutes=45)).isoformat(), "error": "超时", "items": []})
        other = await inv.ingest(c, _batch("macbook", t0 + timedelta(minutes=10), []))  # 别的来源不受影响
        future = await inv.ingest(c, _batch("home", datetime.now(timezone.utc) + timedelta(days=1), []))  # 时钟错了的不收，免得后面正常的全被当成旧的
        snap = await inv.snapshot(c)
        row = await c.fetchrow("SELECT last_seen, miss_count, gone_at FROM inventory WHERE source='cloud_server' AND name='nenrin'")
    assert "rejected" in late and "更早" in late["rejected"] and "rejected" in again and "rejected" in late_err
    assert "rejected" not in other and "比现在晚" in future["rejected"]
    assert row["last_seen"] == t0 and row["miss_count"] == 1 and row["gone_at"] is None  # 旧批次没把它救回来，重发也没多记一次
    assert snap["runs"]["cloud_server"]["collected_at"] == (t0 + timedelta(minutes=60)).isoformat() and snap["runs"]["cloud_server"]["ok"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_old_payload_without_partitions_marks_nothing(pool, clean):
    """部署时 Mac 上可能还是旧版采集器：没有分区状态的批次覆盖范围不明，只更新看到的，不标任何缺失。"""
    t0 = datetime.now(timezone.utc) - timedelta(hours=3)
    items = inv.parse_linux(LINUX_OUT)
    async with pool.acquire() as c:
        await inv.ingest(c, _batch("cloud_server", t0, items, parts=None))
        n = await inv.ingest(c, _batch("cloud_server", t0 + timedelta(minutes=30), [i for i in items if i["kind"] == "machine"], parts=None))
        snap = await inv.snapshot(c)
        seen = {r["kind"]: r["last_seen"] for r in await c.fetch("SELECT kind, max(last_seen) AS last_seen FROM inventory GROUP BY kind")}
    assert n["machine"] == 1 and n["missing"] == 0 and n["gone"] == 0
    assert {k: len(v) for k, v in snap["items"]["cloud_server"].items()} == {"machine": 1, "service": 2, "container": 1, "port": 2, "route": 1}
    assert seen["machine"] == t0 + timedelta(minutes=30) and seen["container"] == t0
    assert snap["runs"]["cloud_server"]["partitions"] is None and snap["missing"] == [] and snap["gone"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_cli_records_failed_sources(pool, clean, settings, monkeypatch, capsys):
    """回归：命令行 print(error or ingest(...)) 短路，整个来源连不上时根本没写库，页面一直显示上次成功。原因里不留 IP。"""
    from hakoniwa import cli

    async def conn():
        c = await asyncpg.connect(settings.dsn)
        await db._init_conn(c)
        return c
    at = datetime.now(timezone.utc).isoformat()
    monkeypatch.setattr(cli, "_jconn", conn)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps([{"source": "home", "via": "ssh home", "collected_at": at, "items": [],
                                                              "error": "ssh: connect to host 192.168.1.20 port 22: Operation timed out"}])))
    await cli.inventory_ingest(argparse.Namespace())
    async with pool.acquire() as c:
        run = await c.fetchrow("SELECT ok, error FROM inventory_runs WHERE source='home'")
    assert run is not None and run["ok"] is False and "timed out" in run["error"] and "192.168" not in run["error"]
    assert "home" in capsys.readouterr().out


@pytest.mark.asyncio(loop_scope="session")
async def test_migration_turns_old_gone_into_pending(settings):
    """生产上旧规则一次没看到就标了 gone_at，可能是局部失败误判：迁移改回待确认，下一次完整采到这个分区再定。"""
    files = dict(db._migration_files())
    c = await asyncpg.connect(settings.dsn)
    try:
        await c.execute("DROP SCHEMA IF EXISTS mig_inv CASCADE; CREATE SCHEMA mig_inv; SET search_path TO mig_inv")
        await c.execute(files["006_inventory.sql"])
        await c.execute("""INSERT INTO inventory(source, kind, key, name, last_seen, gone_at) VALUES
                           ('cloud_server', 'container', 'a', 'a', '2026-11-06T10:00:00Z', NULL), ('cloud_server', 'container', 'b', 'b', '2026-11-06T09:00:00Z', '2026-11-06T10:00:00Z')""")
        await c.execute("INSERT INTO inventory_runs(source, collected_at, ok) VALUES ('cloud_server', '2026-11-06T10:00:00Z', true)")
        await c.execute(files["013_inventory_partitions.sql"])
        rows = {r["key"]: r for r in await c.fetch("SELECT key, last_seen, missing_since, miss_count, gone_at FROM inventory")}
        assert rows["a"]["miss_count"] == 0 and rows["a"]["missing_since"] is None and rows["a"]["gone_at"] is None
        assert rows["b"]["miss_count"] == 1 and rows["b"]["gone_at"] is None and rows["b"]["missing_since"] == datetime(2026, 11, 6, 10, tzinfo=timezone.utc)
        assert await c.fetchval("SELECT partitions FROM inventory_runs") is None  # 旧的采集记录：覆盖范围不明
    finally:
        await c.execute("DROP SCHEMA IF EXISTS mig_inv CASCADE")
        await c.close()


def test_macos_listen_survives_truncated_multibyte_process_names(tmp_path):
    """回归（2026-11-09）：lsof 把中文进程名截成半个字符，macOS 的 sort 在 UTF-8 下报 Illegal byte sequence，
    MacBook 的监听端口整段没采到。"""
    stubs = (
        "scutil() { echo host_12; }\nsysctl() { echo 1; }\ndf() { :; }\nplutil() { return 1; }\nlaunchctl() { printf 'PID Status Label\\n'; }\n"
        "docker() { return 0; }\nbrew() { return 0; }\n"
        "lsof() { printf 'COMMAND PID USER FD TYPE DEVICE SIZE NODE NAME\\nnode 1 u 3u IPv4 0 0t0 TCP 127.0.0.1:3000\\n\\xe5\\x80 2 u 3u IPv4 0 0t0 TCP 127.0.0.1:4000\\n'; }\n"
    )
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8"}
    out = subprocess.run(["bash", "-s"], input=(stubs + inv.MACOS).encode(), capture_output=True, timeout=30, env=env).stdout.decode("utf-8", "replace")
    assert inv.script_parts("macos", out)["listen"] == {"ok": True}
    assert "127.0.0.1:3000|node" in out and "127.0.0.1:4000|" in out


def test_plain_reason_turns_raw_errors_into_plain_words():
    """设备页原来直接贴原始报错（docker.sock 路径、sort 报错之类）。认得出的换成一句人话，认不出的原样。"""
    assert inv.plain_reason("failed to connect to the docker API at unix:///var/run/docker.sock; check if the daemon is running") == "Docker 没开"
    assert inv.plain_reason("sort: Illegal byte sequence") == "进程名里有读不了的字符"
    assert inv.plain_reason("ssh: connect to host <IP> port 22: Operation timed out") == "这台机器连不上"
    assert inv.plain_reason("Permission denied (publickey).") == "这台机器拒绝了登录"
    assert inv.plain_reason("列到了上限 100 个，可能没列全") == "列到了上限 100 个，可能没列全"
    assert inv.plain_reason(None) == ""


SECRET_VALUE = "sk-live-DO-NOT-LEAK-0123456789abcdef"


def _fake_home(home):
    """假的家目录：几种真实摆法的密钥文件，值都是同一个记号，用来确认它绝不出现在采集输出里。"""
    files = {
        "services/nenrin/.env": (0o600, f"NENRIN_DATABASE_URL=postgres://u:{SECRET_VALUE}@h/db\nNENRIN_PORT=8878\nexport NENRIN_API_KEY='{SECRET_VALUE}'\n"),
        "services/nenrin/.env.bak-before-x": (0o600, f"NENRIN_API_KEY={SECRET_VALUE}\n"),
        "services/nenrin/.env.example": (0o644, "NENRIN_API_KEY=\n"),
        "services/nenrin/.secrets/cursor.key": (0o600, SECRET_VALUE),
        "services/alist/config/mytoken.txt": (0o644, SECRET_VALUE),
        "services/app/data/.env": (0o644, f"APP_TOKEN={SECRET_VALUE}\n"),
        "services/app/.venv/lib/secret_thing.key": (0o600, SECRET_VALUE),
        "services/app/token_field.py": (0o644, f"X='{SECRET_VALUE}'\n"),
        "claude code/proj/web/.env": (0o600, f"SESSION_SECRET={SECRET_VALUE}\nDEBUG=1\n"),
        ".ssh/id_ed25519": (0o600, SECRET_VALUE),
        ".ssh/id_ed25519.pub": (0o644, "ssh-ed25519 AAAA"),
    }
    for rel, (mode, body) in files.items():
        f = home / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
        f.chmod(mode)


def test_secrets_section_lists_locations_but_never_values(tmp_path):
    """真脚本、假家目录：只出位置、权限、改动时间和像密钥的变量名；值、示例文件、公钥、源码、依赖目录都不出。"""
    _fake_home(tmp_path)
    # stat 两个平台写法不同：测试机是 macOS 时把 Linux 写法转过去
    stubs = ("systemctl() { :; }\npodman() { :; }\nsudo() { return 1; }\nhostname() { echo box; }\nnproc() { echo 1; }\n"
             "stat() { command stat -c '%a|%Y' \"$3\" 2>/dev/null || command stat -f '%Lp|%m' \"$3\"; }\n")
    out = subprocess.run(["bash", "-s"], input=stubs + inv.LINUX, capture_output=True, text=True, timeout=30,
                         env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}).stdout
    assert inv.script_parts("linux", out)["secrets"] == {"ok": True}
    assert SECRET_VALUE not in out and "DO-NOT-LEAK" not in out and str(tmp_path) not in out.split("@@secrets")[1]   # 值不出；家目录写成 ~
    sec = {i["detail"]["path"]: i for i in inv.parse_linux(out) if i["kind"] == "secret"}
    assert set(sec) == {"~/services/nenrin/.env", "~/services/nenrin/.env.bak-before-x", "~/services/nenrin/.secrets/cursor.key",
                        "~/services/alist/config/mytoken.txt", "~/services/app/data/.env", "~/claude code/proj/web/.env", "~/.ssh/id_ed25519"}
    env = sec["~/services/nenrin/.env"]
    assert env["name"] == "nenrin/.env" and env["key"] == "file:~/services/nenrin/.env"
    assert env["detail"] | {"modified": None} == {"where": "file", "path": "~/services/nenrin/.env", "owner": "nenrin", "type": "env", "mode": "600", "loose": False,
                                                 "modified": None, "vars": ["NENRIN_API_KEY", "NENRIN_DATABASE_URL"], "backup": False}   # NENRIN_PORT 不像密钥，不列
    assert env["detail"]["modified"] == datetime.now(timezone.utc).date().isoformat()
    assert sec["~/services/nenrin/.env.bak-before-x"]["detail"]["backup"] is True
    assert sec["~/services/alist/config/mytoken.txt"]["detail"] | {"modified": None} == {
        "where": "file", "path": "~/services/alist/config/mytoken.txt", "owner": "alist", "type": "credential", "mode": "644", "loose": True, "modified": None, "vars": [], "backup": False}
    assert sec["~/claude code/proj/web/.env"]["detail"]["owner"] == "proj" and sec["~/claude code/proj/web/.env"]["detail"]["vars"] == ["SESSION_SECRET"]
    assert sec["~/.ssh/id_ed25519"]["detail"]["type"] == "ssh_key" and sec["~/.ssh/id_ed25519"]["detail"]["owner"] == "ssh"


def test_keychain_items_and_secret_partitions():
    mac = inv.parse_macos("@@host\nname=m\n@@secrets\n~/.codex/auth.json|600|1794172677\n~/.codex/auth.json|600|1794172677\n@@keychain\n"
                          "nenrin-hook-claude|20261031120000\nCodex Safe Storage|\n@@end\n")
    sec = [i for i in mac if i["kind"] == "secret"]
    assert [(i["key"], i["detail"]["owner"], i["detail"]["modified"]) for i in sec] == [
        ("file:~/.codex/auth.json", "codex", "2026-11-08"), ("keychain:nenrin-hook-claude", "nenrin", "2026-10-31"), ("keychain:Codex Safe Storage", "codex", None)]
    assert [inv.partition_of("macos", "secret", i["key"]) for i in sec] == ["secrets", "keychain", "keychain"]
    assert inv.partition_of("linux", "secret", "file:~/x") == "secrets" and "secrets" not in inv.PARTS["windows"]
    assert "security dump-keychain) ||" in inv.MACOS and "dump-keychain -d" not in inv.MACOS   # 只看条目名，不解密
    # 旧版采集器没报告这两个分区：算没采到，不拿来判断消失
    old = _script("@@host\nname=m\n@@agents\n@@loaded\n@@brew\n@@containers\n@@listen\n@@tunnel\n@@repos\n@@end\n")
    parts = inv.script_parts("macos", old)
    assert parts["secrets"]["ok"] is False and parts["keychain"]["ok"] is False and parts["repos"] == {"ok": True}


@pytest.mark.asyncio(loop_scope="session")
async def test_secrets_overview_filters_and_flags(pool, clean):
    t0 = datetime.now(timezone.utc) - timedelta(hours=1)
    items = inv.parse_secrets(["~/services/nenrin/.env|600|1794172677|NENRIN_API_KEY", "~/services/nenrin/.env.bak-1|600|1794172677|",
                               "~/services/alist/config/mytoken.txt|644|1794172677|"])
    mac = inv.parse_keychain(["nenrin-hook-claude|20261031120000"])
    async with pool.acquire() as c:
        await inv.ingest(c, _batch("cloud_server", t0, [{"kind": "machine", "key": "machine", "name": "cloud_server", "detail": {}}] + items))
        await inv.ingest(c, _batch("macbook", t0, mac, parts={**_ok("macos"), "secrets": {"ok": False, "error": "x"}}))
        snap = await inv.snapshot(c)
    allv = inv.secrets_overview(snap)
    assert allv["total"] == 4 and allv["by_machine"] == {"cloud_server": 3, "macbook": 1} and allv["backups"] == 1
    assert allv["loose"] == [{"machine": "cloud_server", "at": "~/services/alist/config/mytoken.txt", "mode": "644"}]
    assert allv["runs"]["cloud_server"]["complete"] is True and allv["runs"]["macbook"]["complete"] is False and "home" not in allv["runs"]
    nen = inv.secrets_overview(snap, owner="Nenrin")
    assert [(r["machine"], r["at"]) for r in nen["items"]] == [("macbook", "钥匙串：nenrin-hook-claude"), ("cloud_server", "~/services/nenrin/.env"), ("cloud_server", "~/services/nenrin/.env.bak-1")]
    assert nen["items"][1]["vars"] == ["NENRIN_API_KEY"] and inv.secrets_overview(snap, source="macbook")["total"] == 1


# ---------- 2026-11-11 ACT-301/402：workstation_3 的 OrbStack 没开、采集器拆开跑 ----------

def _containers_script():
    body = "p_containers()" + inv.MACOS.split("p_containers()")[1].split("p_brew()")[0]
    return inv.SH_SEC + body + "\nsec containers p_containers\necho @@end\n"


def _fake_docker(tmp_path, behaviour):
    """假的 docker：behaviour=ok 默认就能连；orbstack 只有 DOCKER_HOST 指到 OrbStack 的 socket 才能连；其余按 behaviour 报错。"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "docker").write_text(f"""#!/bin/bash
mode={behaviour}
sock="$HOME/.orbstack/run/docker.sock"
if [ "$mode" = ok ] || {{ [ "$mode" = orbstack ] && [ "$DOCKER_HOST" = "unix://$sock" ]; }}; then
  echo 'web|nginx:1|running|Up 2 hours|0.0.0.0:80->80/tcp'; exit 0
fi
case "$mode" in
  nosock) echo "failed to connect to the docker API at unix://$sock; check if the path is correct and if the daemon is running: dial unix $sock: connect: no such file or directory" >&2;;
  refused) echo "Cannot connect to the Docker daemon at unix://$HOME/.docker/run/docker.sock. Is the docker daemon running?: connect: connection refused" >&2;;
  denied) echo "permission denied while trying to connect to the Docker daemon socket" >&2;;
  *) echo "dial unix $sock: connect: no such file or directory" >&2;;
esac
exit 1
""")
    (bin_dir / "docker").chmod(0o755)
    return bin_dir


def _run_containers(behaviour, sockets=()):
    """HOME 放在 /tmp 下的短路径里：unix socket 路径在 macOS 上不能超过 104 个字符，pytest 的 tmp_path 太长。"""
    import shutil
    import socket as _socket
    import tempfile
    from pathlib import Path
    root = Path(tempfile.mkdtemp(prefix="hk", dir="/tmp"))
    try:
        home = root / "h"
        home.mkdir()
        for rel in sockets:
            p = home / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            s = _socket.socket(_socket.AF_UNIX)
            s.bind(str(p))
            s.close()                                          # 文件留着、没人听：和 Docker Desktop 留下的旧 socket 一样
        bin_dir = _fake_docker(root, behaviour)
        return subprocess.run(["bash", "-s"], input=_containers_script(), capture_output=True, text=True, timeout=30,
                              env={"HOME": str(home), "PATH": f"{bin_dir}:/usr/bin:/bin"}).stdout.replace("\r", "")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_macos_containers_engine_off_is_empty_not_a_broken_partition():
    """workstation_3 的 OrbStack 没开（socket 不存在），旧版整段报「failed to connect to the docker API」，盘点一直有一个坏分区。
    引擎没开 = 没有在跑的容器，按空算；Docker Desktop 留下的没人听的旧 socket 也一样。"""
    assert "@@containers\n@@ok" in _run_containers("nosock")
    assert "@@containers\n@@ok" in _run_containers("refused", sockets=(".docker/run/docker.sock",))


def test_macos_containers_finds_orbstack_socket_when_default_context_misses():
    out = _run_containers("orbstack", sockets=(".orbstack/run/docker.sock",))
    assert "web|nginx:1|running" in out and "@@ok" in out


def test_macos_containers_default_context_works():
    out = _run_containers("ok")
    assert "web|nginx:1|running" in out and "@@ok" in out


def test_macos_containers_real_errors_still_fail_the_partition():
    """权限之类的真错不能当成「没有容器」：分区报失败、带原因，条目不会被误判消失。"""
    out = _run_containers("denied")
    assert "@@fail permission denied" in out


def _collector_module(name):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, "deploy/mac/alife-collector.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _split_args(col, **kw):
    import argparse
    base = dict(vault="/v", photos="/p.photoslibrary", photos_since="", server="https://x", name="macbook", bootstrap=False, allow_mass_delete=False, only="", no_heartbeat=False)
    return argparse.Namespace(**(base | kw))


def test_collector_split_runs_photos_first_then_vault_with_own_limits_and_heartbeat_from_last_ok_part():
    col = _collector_module("collector_split_a")
    calls = []

    def runner(argv, part, seconds):
        calls.append((part, seconds, argv))
        return 0
    assert col.run_split(_split_args(col), runner) == 0
    assert [c[0] for c in calls] == ["photos", "vault"]
    assert calls[0][1] == col.PART_SECONDS["photos"] and calls[1][1] == col.PART_SECONDS["vault"]
    assert sum(col.PART_SECONDS.values()) <= col.WALL_SECONDS                                    # 两块加起来不超过原来的整轮上限
    photos_argv, vault_argv = calls[0][2], calls[1][2]
    assert photos_argv[2:4] == ["--only", "photos"] and "--photos" in photos_argv and "--vault" not in photos_argv and "--no-heartbeat" in photos_argv
    assert vault_argv[2:4] == ["--only", "vault"] and "--vault" in vault_argv and "--photos" not in vault_argv and "--no-heartbeat" not in vault_argv   # 前面都成功：最后一块报心跳


def test_collector_split_one_part_failing_does_not_stop_the_other_and_withholds_heartbeat():
    col = _collector_module("collector_split_b")
    calls = []

    def photos_hang(argv, part, seconds):
        calls.append((part, argv))
        return 3 if part == "photos" else 0
    assert col.run_split(_split_args(col), photos_hang) == 3
    assert [c[0] for c in calls] == ["photos", "vault"] and "--no-heartbeat" in calls[1][1]       # 照片没成：Obsidian 照跑，但不报心跳

    calls.clear()

    def vault_hang(argv, part, seconds):
        calls.append(part)
        return 3 if part == "vault" else 0
    assert col.run_split(_split_args(col, allow_mass_delete=True, photos_since="2026-11-01", bootstrap=True), vault_hang) == 3
    assert calls == ["photos", "vault"]
    argv = col._child_argv(_split_args(col, allow_mass_delete=True, photos_since="2026-11-01", bootstrap=True), "vault")
    assert "--allow-mass-delete" in argv and "--bootstrap" in argv and "--photos-since" not in argv
    argv = col._child_argv(_split_args(col, allow_mass_delete=True, photos_since="2026-11-01"), "photos")
    assert "--photos-since" in argv and "2026-11-01" in argv and "--allow-mass-delete" not in argv


def test_collector_hung_vault_is_killed_on_its_own_deadline_and_photos_already_done(tmp_path, monkeypatch):
    """回归（ACT-402）：iCloud 目录 opendir 卡死过去会卡满整轮 120 秒、看门狗把照片采集一起杀掉。现在 Obsidian 卡住只杀它自己。"""
    import sys
    import time
    col = _collector_module("collector_split_c")
    monkeypatch.setattr(col, "LOG", str(tmp_path / "log"))
    monkeypatch.setattr(col, "PART_SECONDS", {"photos": 10, "vault": 0.5})
    marker = tmp_path / "photos-done"
    scripts = {"photos": f"open({str(marker)!r}, 'w').write('ok')", "vault": "import time; time.sleep(120)"}
    monkeypatch.setattr(col, "_child_argv", lambda a, part: [sys.executable, "-c", scripts[part]])
    t0 = time.time()
    rc = col.run_split(_split_args(col))
    assert time.time() - t0 < 8 and rc == 3 and marker.read_text() == "ok"
    log = (tmp_path / "log").read_text(encoding="utf-8")
    assert "vault 这一块" in log and "photos 这一块" not in log


def test_collector_main_with_both_parts_delegates_and_with_only_runs_inline(tmp_path, monkeypatch):
    col = _collector_module("collector_split_d")
    monkeypatch.setattr(col, "STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(col, "LOG", str(tmp_path / "log"))
    got = []
    monkeypatch.setattr(col, "run_split", lambda a, runner=None: got.append((a.vault, a.photos)) or 7)
    vault = tmp_path / "vault"; vault.mkdir(); (vault / "a.md").write_text("一篇", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["c", "--vault", str(vault), "--photos", str(tmp_path / "x.photoslibrary"), "--name", "t"])
    assert col.main() == 7 and got == [(str(vault), str(tmp_path / "x.photoslibrary"))]
    # 子进程：--only vault 只采 Obsidian，不碰（打不开的）照片库
    monkeypatch.setattr("sys.argv", ["c", "--vault", str(vault), "--photos", str(tmp_path / "x.photoslibrary"), "--only", "vault", "--name", "t", "--no-heartbeat"])
    monkeypatch.setattr(col, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("第一次只记状态，不该发送")))
    assert col.main() == 0 and len(got) == 1
    assert not (tmp_path / "log").exists() or "读不了照片库" not in (tmp_path / "log").read_text(encoding="utf-8")


def test_collector_no_heartbeat_flag_and_entry_watchdog_seconds(tmp_path, monkeypatch):
    import json as _json
    col = _collector_module("collector_split_e")
    monkeypatch.setattr(col, "STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(col, "LOG", str(tmp_path / "log"))
    monkeypatch.setattr(col, "keychain", lambda *a, **k: "hk_test")
    sent = []
    monkeypatch.setattr(col, "post", lambda server, key, evs: sent.append(evs) or {"events": [{"created": True} for _ in evs]})
    vault = tmp_path / "vault"; vault.mkdir(); (vault / "a.md").write_text("一篇", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["c", "--vault", str(vault), "--name", "t"])
    assert col.main() == 0                                           # 第一次只记状态
    (vault / "b.md").write_text("二篇", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["c", "--vault", str(vault), "--name", "t", "--no-heartbeat"])
    assert col.main() == 0 and [e["kind"] for e in sent[0]] == ["obsidian.changed"]       # 有变化照送，但不带心跳
    (vault / "c.md").write_text("三篇", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["c", "--vault", str(vault), "--name", "t"])
    assert col.main() == 0 and [e["kind"] for e in sent[1]] == ["obsidian.changed", "heartbeat"]
    assert _json.load(open(tmp_path / "state" / "collector-t.json"))["heartbeat"] > 0
    # 入口看门狗：单块沿用整轮上限；拆开跑的父进程等得下两块；子进程比父进程给它的上限早 5 秒退
    assert col._entry_wall(["--vault", "/v"]) == col.WALL_SECONDS and col._entry_wall(["--photos", "/p"]) == col.WALL_SECONDS
    assert col._entry_wall(["--vault", "/v", "--photos", "/p"]) > sum(col.PART_SECONDS.values())
    assert col._entry_wall(["--only", "vault", "--vault", "/v"]) == col.PART_SECONDS["vault"] - 5
    assert col._entry_wall(["--only", "photos"]) == col.PART_SECONDS["photos"] - 5
