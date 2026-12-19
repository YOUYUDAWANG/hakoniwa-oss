"""实际在跑什么：到各台机器上看一眼，整理成一份清单（inventory 表）。

来源和采集方式：
- oci（Oracle Linux）：systemd 系统和用户服务、定时器、podman 容器、监听端口、cloudflared 隧道的域名路由、规格、密钥文件的位置。
- macbook、macmini（macOS）：launchd 常驻任务、监听端口、容器、brew 服务、隧道路由、本地仓库、规格、密钥文件和钥匙串条目的位置。
- home（Windows）：规格、显卡、非微软的服务和计划任务、监听端口。
- github：仓库列表（gh）。
- cpa：模型网关接了哪些模型厂商（用管家配的 key 拉 /models）。

密钥只记放在哪：文件路径（家目录写成 ~）、权限、改动时间、像密钥的变量名，和钥匙串里自家工具的条目名；不读、不记任何密钥的值。
只记名字、状态、规格、端口、镜像、域名；不记进程启动参数（里面可能带 token）、不记 IP、仓库地址里的账号密码去掉。
本机的直接跑；别的机器走用户已有的 ssh（BatchMode，不会弹密码）。一台连不上只记这一台失败，不影响别的。
每台按分区（规格、服务、容器、域名、仓库……）报告采全了没有。只在采全的分区里判断谁不见了：先标待确认，连续两次完整采集都没看到才算消失。
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
from datetime import datetime, timedelta, timezone
from collections.abc import Callable, Iterator, Mapping
from typing import Any

import asyncpg

# 脚本按分区报告：每段先打 @@名字和内容，最后一行 @@ok，或 @@fail 加原因。命令出错要报出来，不能当成「没有」。
# 分区里的命令从 /dev/null 读，免得把后面的脚本（从标准输入喂进去的）读走；出错信息先写临时文件，不用管道，免得后台进程拿着管道卡住。
SH_SEC = r"""
_err=$(mktemp 2>/dev/null || echo "/tmp/hakoniwa-collect.$$")
trap 'rm -f "$_err"' EXIT
sec() {
  local name=$1 rc msg; shift
  echo "@@$name"
  "$@" 2>"$_err" </dev/null; rc=$?
  if [ "$rc" -eq 0 ]; then echo "@@ok"; return; fi
  msg=$(grep -v '^[[:space:]]*$' "$_err" | tail -n 1)
  echo "@@fail ${msg:-退出码 $rc}"
}
_names() {  # 环境变量文件里像密钥的变量名。只打名字，等号后面的值不输出
  grep -oE '^[[:space:]]*(export[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*=' "$1" 2>/dev/null | sed -E 's/^[[:space:]]*(export[[:space:]]+)?//; s/=$//' \
    | grep -iE 'KEY|TOKEN|SECRET|PASS|CREDENTIAL|COOKIE|DSN|DATABASE_URL|WEBHOOK|AUTH' | sort -u | head -40 | paste -sd, -
}
_secret_files() {  # $1 $2 是 stat 的参数（两个平台写法不同），其余是要看的路径。只列位置、权限、改动时间，不读内容
  local a=$1 b=$2 f shown names; shift 2
  for f in "$@"; do
    [ -f "$f" ] || continue
    case "$f" in *.pub|*.example|*.sample|*.template) continue;; esac
    case "$f" in "$HOME"/*) shown="~${f#"$HOME"}";; *) shown=$f;; esac
    names=""   # case 不能写进 $( ) 里：macOS 自带的 bash 3.2 会把分支的右括号当成命令替换的结尾
    case "$f" in *.env|*/.env*) names=$(_names "$f");; esac
    echo "$shown|$(stat "$a" "$b" "$f" 2>/dev/null)|$names"
  done
  return 0
}
_secret_scan() {  # 在自己放服务和项目的目录里按文件名找像密钥的文件（环境变量文件、.key、.pem、名字带 token/secret 的）；源码和依赖目录不看
  local IFS=$'\n' roots=() r
  for r in "$HOME/services" "$HOME/claude code" "$HOME/Developer"; do [ -d "$r" ] && roots+=("$r"); done
  [ ${#roots[@]} -gt 0 ] || return 0
  set -f
  _secret_files "$1" "$2" $(find "${roots[@]}" -maxdepth 3 -type f \
    \( -name '.env*' -o -name '*.env' -o -name '*.key' -o -name '*.pem' -o -name '*token*' -o -name '*secret*' -o -name 'credentials*' \) \
    -not -path '*/node_modules/*' -not -path '*/.venv/*' -not -path '*/.git/*' -not -path '*/site-packages/*' -not -path '*/tests/*' -not -path '*/hakoniwa-worktrees/*' -not -path '*/.build/*' -not -path '*/dist/*' \
    -not -name '*.py' -not -name '*.js' -not -name '*.ts' -not -name '*.tsx' -not -name '*.go' -not -name '*.rs' -not -name '*.md' -not -name '*.sh' \
    -not -name '*.html' -not -name '*.css' -not -name '*.lock' -not -name 'cert*.pem' -not -name '*cert.pem' 2>/dev/null | sort | head -500)
  set +f
}
_config_secret_scan() {  # ~/.config 与 ~/.hakoniwa 里的凭据/API Key 位置（只记路径、权限、改动时间、.env 变量名，绝不读值）
  local IFS=$'\n' roots=() r
  for r in "$HOME/.config" "$HOME/.hakoniwa"; do [ -d "$r" ] && roots+=("$r"); done
  [ ${#roots[@]} -gt 0 ] || return 0
  set -f
  _secret_files "$1" "$2" $(find "${roots[@]}" -maxdepth 2 -type f \
    \( -name '.env*' -o -name '*.env' -o -name '*.key' -o -name '*.pem' -o -name '*.pass' -o -name '*-key' -o -name '*api_key*' -o -name '*api-key*' -o -name '*token*' -o -name '*secret*' -o -name 'credentials*' -o -name 'hosts.yml' \) \
    -not -path '*/cache/*' -not -path '*/tmp/*' -not -path '*/runtime/*' -not -path '*/backups/*' -not -path '*/logs/*' \
    -not -name '*.py' -not -name '*.js' -not -name '*.ts' -not -name '*.md' -not -name '*.sh' -not -name '*.lock' -not -name '*.log' -not -name '*.bak*' -not -name '*.plist*' 2>/dev/null | sort | head -200)
  set +f
}
"""

LINUX = SH_SEC + r"""
export PATH=/usr/local/bin:/usr/bin:/bin:$PATH
p_host() {
  echo "name=$(hostname)"
  echo "kernel=$(uname -sr)"
  echo "arch=$(uname -m)"
  . /etc/os-release 2>/dev/null; echo "os=$PRETTY_NAME"
  echo "cpus=$(nproc)"
  echo "mem=$(awk '/MemTotal/{print $2*1024}' /proc/meminfo)"
  df -B1 -P / | awk 'NR==2{print "disk_total="$2; print "disk_used="$3}'
  echo "uptime=$(cut -d' ' -f1 /proc/uptime)"
}
p_units() {  # $1 为空是系统级，--user 是用户级
  local list
  list=$(systemctl $1 list-units --type=service,timer --all --no-legend --plain) || return
  [ -z "$list" ] || systemctl $1 show -p Id -p FragmentPath -p ActiveState -p SubState -p Description $(printf '%s\n' "$list" | awk '{print $1}')
}
p_containers() {  # 没装 podman 就是没有容器；装了但出错算没采到
  command -v podman >/dev/null || return 0
  podman ps -a --format '{{.Names}}|{{.Image}}|{{.State}}|{{.Status}}|{{.Ports}}'
}
p_listen() {  # 要 sudo 才看得到所有进程名；没有就算没采到，不拿缺了进程名的结果去比
  local out
  out=$(sudo -n ss -ltnpH) || { echo "没有免密 sudo，看不全进程名" >&2; return 1; }
  [ -z "$out" ] || printf '%s\n' "$out" | awk '{print $4"|"$6}'
}
p_tunnel() {  # /etc/cloudflared 要 sudo 读；读不了算没采到，不当成没有域名
  local f rc=0
  if [ -d /etc/cloudflared ]; then
    sudo -n sh -c 'for f in /etc/cloudflared/*.yml; do [ -f "$f" ] || continue; echo "##file $f"; cat "$f" || exit 1; done' \
      || { echo "读不了 /etc/cloudflared（要免密 sudo）" >&2; rc=1; }
  fi
  for f in "$HOME"/services/*/tunnel.yml; do
    [ -f "$f" ] || continue
    echo "##file $f"; cat "$f" || rc=1
  done
  return $rc
}
sec host p_host
sec system_units p_units
sec user_units p_units --user
sec containers p_containers
sec listen p_listen
p_secrets() {
  _secret_scan -c '%a|%Y'
  _config_secret_scan -c '%a|%Y'
  _secret_files -c '%a|%Y' "$HOME"/.ssh/id_* "$HOME"/.config/rclone/rclone.conf "$HOME"/.agent-autoloop/master.key "$HOME"/.cloudflared/*.json "$HOME"/.config/gh/hosts.yml
}
sec tunnel p_tunnel
sec secrets p_secrets
echo "@@end"
"""

MACOS = SH_SEC + r"""
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH
p_host() {
  echo "name=$(scutil --get LocalHostName 2>/dev/null || hostname -s)"
  echo "alias=$(scutil --get ComputerName 2>/dev/null)"
  echo "os=macOS $(sw_vers -productVersion)"
  echo "model=$(sysctl -n hw.model)"
  echo "chip=$(sysctl -n machdep.cpu.brand_string 2>/dev/null)"
  echo "cpus=$(sysctl -n hw.ncpu)"
  echo "mem=$(sysctl -n hw.memsize)"
  df -k /System/Volumes/Data 2>/dev/null | awk 'NR==2{print "disk_total="$2*1024; print "disk_used="$3*1024}'
  echo "boot=$(sysctl -n kern.boottime | sed -E 's/^[{] sec = ([0-9]+),.*/\1/')"
}
p_agents() {
  local f l p s
  for f in "$HOME"/Library/LaunchAgents/*.plist /Library/LaunchAgents/*.plist /Library/LaunchDaemons/*.plist; do
    [ -f "$f" ] || continue
    l=$(plutil -extract Label raw -o - "$f" 2>/dev/null) || l=$(basename "$f" .plist)
    p=$(plutil -extract ProgramArguments.0 raw -o - "$f" 2>/dev/null) || p=$(plutil -extract Program raw -o - "$f" 2>/dev/null) || p=""
    case "$f" in "$HOME"/*) s=user;; /Library/LaunchDaemons/*) s=daemon;; *) s=global;; esac
    echo "$s|$l|$(basename "$p")"
  done
  return 0
}
p_loaded() {
  local out
  out=$(launchctl list) || return
  printf '%s\n' "$out" | awk 'NR>1{print $1"|"$2"|"$3}'
}
p_listen() {  # lsof 什么都没找到也退出 1：有输出就算采到了
  local out rc
  out=$(lsof -nP -iTCP -sTCP:LISTEN); rc=$?
  [ -n "$out" ] || return $(( rc ? rc : 1 ))
  # lsof 把进程名截到 9 个字节，中文名会被截出半个字符；macOS 的 sort 在 UTF-8 下遇到就报 Illegal byte sequence、
  # 整段作废（2026-11-09 MacBook 的监听端口一直没采到）。按字节排就不挑。
  printf '%s\n' "$out" | LC_ALL=C awk 'NR>1{print $9"|"$1}' | LC_ALL=C sort -u
}
p_containers() {  # 没装 docker 就是没有容器。OrbStack / Docker Desktop 的 socket 不在默认位置：依次试默认、OrbStack、/var/run、Docker Desktop。
  # 引擎没开（socket 不存在、没人听：Mac mini 的 OrbStack 就是，docker 报 dial unix ...docker.sock: no such file；Docker Desktop 留下的旧 socket 报 connection refused）
  # = 没有在跑的容器，按空算；别的错（权限、超时……）才是真出错，算没采到。
  command -v docker >/dev/null || return 0
  local fmt='{{.Names}}|{{.Image}}|{{.State}}|{{.Status}}|{{.Ports}}' out s rc real="" tmp
  tmp=$(mktemp 2>/dev/null || echo "/tmp/hakoniwa-docker.$$")
  for s in "" "$HOME/.orbstack/run/docker.sock" /var/run/docker.sock "$HOME/.docker/run/docker.sock"; do
    if [ -z "$s" ]; then
      out=$(docker ps -a --format "$fmt" 2>"$tmp"); rc=$?
    else
      [ -S "$s" ] || continue
      out=$(DOCKER_HOST="unix://$s" docker ps -a --format "$fmt" 2>"$tmp"); rc=$?
    fi
    if [ "$rc" -eq 0 ]; then
      rm -f "$tmp"
      [ -z "$out" ] || printf '%s\n' "$out"
      return 0
    fi
    grep -qiE 'no such file or directory|connection refused|daemon running' "$tmp" || real=$(grep -v '^[[:space:]]*$' "$tmp" | tail -n 1)
  done
  rm -f "$tmp"
  [ -z "$real" ] || { echo "$real" >&2; return 1; }
  return 0
}
p_brew() {
  local out
  command -v brew >/dev/null || return 0
  out=$(brew services list) || return
  printf '%s\n' "$out" | awk 'NR>1{print $1"|"$2}'
}
p_tunnel() {
  local f rc=0
  for f in "$HOME"/.cloudflared/*.yml /etc/cloudflared/*.yml /opt/homebrew/etc/cloudflared/*.yml; do
    [ -f "$f" ] || continue
    echo "##file $(basename "$f")"; cat "$f" || rc=1
  done
  return $rc
}
p_repos() {
  local d r
  for d in "$HOME/claude code"/*/; do
    [ -d "$d/.git" ] || continue
    r=$(git -C "$d" remote get-url origin 2>/dev/null || git -C "$d" remote get-url github 2>/dev/null)
    echo "$(basename "$d")|$r|$(git -C "$d" log -1 --format=%cI 2>/dev/null)|$(git -C "$d" status --porcelain 2>/dev/null | wc -l | tr -d ' ')|$(git -C "$d" rev-parse --abbrev-ref HEAD 2>/dev/null)"
  done
  return 0
}
sec host p_host
sec agents p_agents
sec loaded p_loaded
sec listen p_listen
sec containers p_containers
sec brew p_brew
p_secrets() {
  _secret_scan -f '%Lp|%m'
  _config_secret_scan -f '%Lp|%m'
  _secret_files -f '%Lp|%m' "$HOME"/.ssh/id_* "$HOME"/.config/rclone/rclone.conf "$HOME"/.agent-autoloop/master.key "$HOME"/.cloudflared/*.json "$HOME"/.config/gh/hosts.yml \
    "$HOME"/.codex/auth.json "$HOME"/.claude/.credentials.json "$HOME"/.gemini/oauth_creds.json "$HOME"/.aws/credentials
}
p_keychain() {  # 只看条目名和改动时间：不带 -d，不解密、不弹窗。只留自家工具的条目，别的应用和网站账号不看
  local out
  out=$(security dump-keychain) || return
  printf '%s\n' "$out" | awk '
    /^keychain:/ { if (svce != "") print svce "|" mdat; svce = ""; mdat = "" }
    /"svce"<blob>="/ { s = $0; sub(/.*"svce"<blob>="/, "", s); sub(/"$/, "", s); svce = s }
    /"mdat"<timedate>=/ { if (match($0, /"[0-9]{14}Z/)) mdat = substr($0, RSTART + 1, 14) }
    END { if (svce != "") print svce "|" mdat }' \
    | grep -iE '^(nenrin|alife|hakoniwa|autoloop|agent-autoloop|cpa|mercari|selection|roleworld|antigravity|cursor|codex|grok|claude|uk\.hachimi)' | sort -u
  return 0
}
sec tunnel p_tunnel
sec repos p_repos
sec secrets p_secrets
sec keychain p_keychain
echo "@@end"
"""

# PowerShell 5：每个分区单独 try，出错就在 parts 里记失败和原因，不当成「没有」
WINDOWS = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$o = [ordered]@{ parts = [ordered]@{} }
function Fail($name, $err) { $o.parts[$name] = @{ ok = $false; error = "$($err.Exception.Message)" } }
try {
  $cs = Get-CimInstance Win32_ComputerSystem; $os = Get-CimInstance Win32_OperatingSystem
  $o.host = [ordered]@{ name = $env:COMPUTERNAME; os = $os.Caption; version = $os.Version; model = "$($cs.Manufacturer) $($cs.Model)";
    cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1 -ExpandProperty Name); cpus = $cs.NumberOfLogicalProcessors; mem = $cs.TotalPhysicalMemory;
    boot = $os.LastBootUpTime.ToUniversalTime().ToString('o') }
  $o.gpus = @(Get-CimInstance Win32_VideoController | ForEach-Object { [pscustomobject]@{ name = $_.Name; driver = $_.DriverVersion } })
  $o.disks = @(Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3" | ForEach-Object { [pscustomobject]@{ id = $_.DeviceID; size = $_.Size; free = $_.FreeSpace } })
  $o.parts.host = @{ ok = $true }
} catch { Fail 'host' $_ }
try {
  $o.services = @(Get-CimInstance Win32_Service -Filter "State='Running'" | Where-Object { $_.PathName -notmatch '\\Windows\\|Microsoft' } | ForEach-Object { [pscustomobject]@{ name = $_.Name; display = $_.DisplayName; start = $_.StartMode } })
  $o.parts.services = @{ ok = $true }
} catch { Fail 'services' $_ }
try {
  $o.tasks = @(Get-ScheduledTask | Where-Object { $_.TaskPath -notlike '\Microsoft\*' -and $_.State -ne 'Disabled' } | ForEach-Object { [pscustomobject]@{ name = $_.TaskName; path = $_.TaskPath; state = "$($_.State)" } })
  $o.parts.tasks = @{ ok = $true }
} catch { Fail 'tasks' $_ }
try {
  # 端口和进程对上时进程可能刚好退出：查不到进程名不算整段失败
  $o.listen = @(Get-NetTCPConnection -State Listen | ForEach-Object { [pscustomobject]@{ port = $_.LocalPort; addr = $_.LocalAddress; proc = (Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue).ProcessName } } | Sort-Object port, proc -Unique)
  $o.parts.listen = @{ ok = $true }
} catch { Fail 'listen' $_ }
$o | ConvertTo-Json -Depth 4 -Compress
"""

# 每个来源怎么采：平台、ssh 主机名（None 是本机）。机器来自配置（settings.machines），GitHub 和模型网关是固定的两个来源。
FIXED_SOURCES: dict[str, tuple[str, str | None]] = {"github": ("github", None), "cpa": ("cpa", None)}
FIXED_LABELS = {"github": "GitHub", "cpa": "CPA 模型网关"}


class _FromSettings(Mapping[str, Any]):
    """每次读都按当前配置算，配置改了（或测试换了配置）不用重新 import。"""

    def __init__(self, build: Callable[[], dict[str, Any]]):
        self._build = build

    def __getitem__(self, key: str) -> Any:
        return self._build()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._build())

    def __len__(self) -> int:
        return len(self._build())


def _machines() -> list[Any]:
    from .config import get_settings
    return list(get_settings().machines)


SOURCES: Mapping[str, tuple[str, str | None]] = _FromSettings(lambda: {m.id: (m.platform, m.ssh) for m in _machines()} | FIXED_SOURCES)
LABELS: Mapping[str, str] = _FromSettings(lambda: {m.id: m.label or m.id for m in _machines()} | FIXED_LABELS)
VENDOR_RE = re.compile(r"^(com\.apple\.|com\.google\.(keystone|GoogleUpdater)|com\.citrolabs\.|com\.tencent\.|com\.valvesoftware\.|com\.microsoft\.|com\.adobe\.|us\.zoom\.|com\.docker\.|com\.oracle\.|org\.cups\.|com\.openssh)")
SYSTEM_UNIT_RE = re.compile(r"^(systemd-|dbus|getty@|user@|user-runtime-dir@|podman-|grub-|[0-9a-f]{20,})")


# 分区：采集按分区报告采全了没有，只有采全的分区才拿来判断谁不见了。
# 分区名是采集端（Mac 上的 collect）和写库端（OCI 上的 ingest）的约定，两边版本可能不一样，别随便改名。
PARTS: dict[str, tuple[str, ...]] = {
    "linux": ("host", "system_units", "user_units", "containers", "listen", "tunnel", "secrets"),
    "macos": ("host", "launchd", "brew", "containers", "listen", "tunnel", "repos", "secrets", "keychain"),
    "windows": ("host", "services", "tasks", "listen"),
    "github": ("repos",),
    "cpa": ("models",),
}
_JOINED = {"launchd": ("agents", "loaded")}  # 这几段脚本都成功，这个分区才算采全
PART_LABELS = {"host": "规格", "system_units": "系统服务", "user_units": "用户服务", "launchd": "launchd 任务", "brew": "brew 服务", "containers": "容器",
               "listen": "监听端口", "tunnel": "对外域名", "repos": "仓库", "services": "服务", "tasks": "计划任务", "models": "模型",
               "secrets": "密钥文件", "keychain": "钥匙串"}
GONE_AFTER = 2  # 连续几次完整采集都没看到才算消失
GITHUB_LIMIT = 300
FUTURE_SLACK = timedelta(minutes=10)  # 采集端和 OCI 的时钟允许差这么多


class CollectError(Exception):
    pass


def partition_of(platform: str, kind: str, key: str) -> str | None:
    """一条清单归哪个分区（看 kind 和 key 的前缀）。"""
    if platform in ("linux", "macos", "windows") and kind == "machine":
        return "host"
    if platform == "linux":
        if kind in ("service", "timer"):
            return "user_units" if key.startswith("user:") else "system_units"
        return {"container": "containers", "port": "listen", "route": "tunnel", "secret": "secrets"}.get(kind)
    if platform == "macos":
        if kind == "secret":
            return "keychain" if key.startswith("keychain:") else "secrets"
        if kind == "service":
            return "brew" if key.startswith("brew:") else "launchd"
        return {"container": "containers", "port": "listen", "route": "tunnel", "repo": "repos"}.get(kind)
    if platform == "windows":
        return {"service": "services", "timer": "tasks", "port": "listen"}.get(kind)
    return {"github": {"repo": "repos"}, "cpa": {"model_provider": "models"}}.get(platform, {}).get(kind)


_IPV4 = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])")
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4}(?![\w:])|(?<![\w:])(?:[0-9a-fA-F]{1,4}(?::[0-9a-fA-F]{1,4})*)?::(?:[0-9a-fA-F]{1,4}(?::[0-9a-fA-F]{1,4})*)?(?![\w:])")


def _reason(s: Any) -> str:
    """失败原因：只留一句，去掉 IP 和地址里的账号。"""
    s = clean_url(str(s or "").strip())
    return _IPV6.sub("<IP>", _IPV4.sub("<IP>", s))[:200]


def _combine(platform: str, raw: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """各段的状态归到分区：有一段失败就算失败；该报告没报告的也算没采到。"""
    out = {}
    for p in PARTS[platform]:
        st = [raw.get(r) for r in _JOINED.get(p, (p,))]
        bad = next((x for x in st if x and not x["ok"]), None)
        out[p] = bad or ({"ok": True} if all(st) else {"ok": False, "error": "脚本没报告这个分区"})
    return out


def script_parts(platform: str, text: str) -> dict[str, dict[str, Any]]:
    """Linux、macOS 脚本每段最后的 @@ok / @@fail 原因。"""
    raw: dict[str, dict[str, Any]] = {}
    cur = None
    for line in text.splitlines():
        if line == "@@ok" or line.startswith("@@fail"):
            if cur:
                raw[cur] = {"ok": True} if line == "@@ok" else {"ok": False, "error": _reason(line[6:]) or "出错了"}
            cur = None
        elif line.startswith("@@"):
            cur = line[2:].strip()
    return _combine(platform, raw)


def _sections(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    cur = None
    for line in text.splitlines():
        if line == "@@ok" or line.startswith("@@fail"):
            cur = None
        elif line.startswith("@@"):
            cur = line[2:].strip()
            out[cur] = []
        elif cur:
            out[cur].append(line)
    return out


def _kv(lines: list[str]) -> dict[str, str]:
    return {k.strip(): v.strip() for k, _, v in (ln.partition("=") for ln in lines) if k.strip()}


def _gb(v: Any) -> float | None:
    try:
        return round(float(v) / 1024 ** 3, 1)
    except (TypeError, ValueError):
        return None


def _bind(addr: str) -> str:
    host = addr.rsplit(":", 1)[0].strip("[]")
    if host.startswith("127.") or host in ("::1", "localhost"):
        return "本机"
    if host in ("0.0.0.0", "::", "*", ""):
        return "所有网卡"
    return "指定网卡"


def _port(addr: str) -> int | None:
    m = re.search(r":(\d+)$", addr or "")
    return int(m.group(1)) if m else None


def clean_url(url: str) -> str:
    return re.sub(r"://[^@/]+@", "://", url or "")


def parse_tunnels(lines: list[str]) -> list[dict[str, str]]:
    """cloudflared 配置里的 ingress：hostname → service。只取这两样，凭据文件那些行不碰。"""
    routes, f, host, seen = [], "", None, set()
    for ln in lines:
        if ln.startswith("##file "):
            f, host = ln[7:].strip().rsplit("/", 1)[-1], None
            continue
        m = re.match(r"^\s*-\s*hostname:\s*['\"]?([^'\"\s#]+)", ln)
        if m:
            host = m.group(1)
            continue
        m = re.match(r"^\s*-?\s*service:\s*['\"]?([^'\"\s#]+)", ln)
        if m and host:
            if host not in seen:
                seen.add(host)
                routes.append({"hostname": host, "service": m.group(1), "file": f})
            host = None
    return routes


def _units(lines: list[str], user: bool) -> list[dict[str, Any]]:
    blocks, cur = [], {}
    for ln in lines + [""]:
        if not ln.strip():
            if cur:
                blocks.append(cur)
            cur = {}
            continue
        k, _, v = ln.partition("=")
        cur[k] = v
    out = []
    for b in blocks:
        uid, path = b.get("Id", ""), b.get("FragmentPath", "")
        own = path.startswith("/etc/systemd/system/") if not user else ("/.config/systemd/user/" in path)
        if not uid or not own or SYSTEM_UNIT_RE.match(uid):
            continue
        out.append({"unit": uid, "active": b.get("ActiveState", ""), "sub": b.get("SubState", ""), "description": b.get("Description", ""),
                    "scope": "user" if user else "system"})
    return out


_SECRET_OWNER = re.compile(r"^~/(?:services|claude code|Developer|\.config)/([^/]+)/")


def _when(epoch: str) -> str | None:
    try:
        return datetime.fromtimestamp(int(epoch), timezone.utc).date().isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def parse_secrets(lines: list[str]) -> list[dict[str, Any]]:
    """密钥文件：路径|权限|改动时间|变量名。归属取 ~/services/<名字>/ 或 ~/claude code/<名字>/ 那一层；别人读得到的权限标 loose，备份副本标 backup。"""
    items, seen = [], set()
    for ln in lines:
        p = ln.split("|")
        if len(p) < 3 or not p[0] or p[0] in seen:
            continue
        seen.add(p[0])
        path, mode = p[0], p[1]
        base = path.rsplit("/", 1)[-1]
        m = _SECRET_OWNER.match(path)
        owner = m.group(1) if m else "ssh" if path.startswith("~/.ssh/") else path[2:].split("/")[0].lstrip(".") if path.startswith("~/") else ""
        kind = "ssh_key" if path.startswith("~/.ssh/") else "env" if base.endswith(".env") or base.startswith(".env") else "credential"
        names = [n for n in (p[3].split(",") if len(p) > 3 else []) if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", n)][:40]
        items.append({"kind": "secret", "key": f"file:{path}"[:300], "name": f"{owner}/{base}" if owner and owner != base else base, "detail": {
            "where": "file", "path": path, "owner": owner, "type": kind, "mode": mode, "loose": mode[-2:] != "00" if re.fullmatch(r"[0-7]{3,4}", mode) else None,
            "modified": _when(p[2]), "vars": names, "backup": bool(re.search(r"\.bak|before|\.old|\.orig|~$", base))}})
    return items


def parse_keychain(lines: list[str]) -> list[dict[str, Any]]:
    """钥匙串条目：条目名|改动时间（YYYYMMDDhhmmss）。"""
    items, seen = [], set()
    for ln in lines:
        name, _, mdat = ln.partition("|")
        name = name.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        modified = f"{mdat[:4]}-{mdat[4:6]}-{mdat[6:8]}" if re.fullmatch(r"\d{14}", mdat.strip()) else None
        items.append({"kind": "secret", "key": f"keychain:{name}"[:300], "name": name, "detail": {
            "where": "keychain", "service": name, "owner": re.split(r"[-_. ]", name)[0].lower(), "type": "keychain", "modified": modified}})
    return items


def parse_linux(text: str) -> list[dict[str, Any]]:
    s = _sections(text)
    h = _kv(s.get("host", []))
    items: list[dict[str, Any]] = [{"kind": "machine", "key": "machine", "name": h.get("name", "?"), "detail": {
        "os": h.get("os"), "kernel": h.get("kernel"), "arch": h.get("arch"), "cpus": int(h["cpus"]) if h.get("cpus", "").isdigit() else None,
        "mem_gb": _gb(h.get("mem")), "disk_total_gb": _gb(h.get("disk_total")), "disk_used_gb": _gb(h.get("disk_used")),
        "uptime_days": round(float(h["uptime"]) / 86400, 1) if h.get("uptime") else None}}]
    for u in _units(s.get("system_units", []), False) + _units(s.get("user_units", []), True):
        kind = "timer" if u["unit"].endswith(".timer") else "service"
        name = u["unit"].rsplit(".", 1)[0]
        items.append({"kind": kind, "key": f"{u['scope']}:{u['unit']}", "name": name, "detail": u})
    for ln in s.get("containers", []):
        p = ln.split("|")
        if len(p) >= 4 and p[0]:
            items.append({"kind": "container", "key": p[0], "name": p[0], "detail": {"image": p[1], "state": p[2], "status": p[3], "ports": p[4] if len(p) > 4 else ""}})
    seen = set()
    for ln in s.get("listen", []):
        addr, _, proc = ln.partition("|")
        port = _port(addr)
        m = re.search(r'\(\("([^"]+)"', proc)
        pname = m.group(1) if m else ""
        if port and (port, pname) not in seen:
            seen.add((port, pname))
            items.append({"kind": "port", "key": f"{port}/{pname or '?'}", "name": str(port), "detail": {"port": port, "process": pname, "bind": _bind(addr)}})
    for r in parse_tunnels(s.get("tunnel", [])):
        items.append({"kind": "route", "key": r["hostname"], "name": r["hostname"], "detail": {"service": r["service"], "tunnel": r["file"]}})
    items += parse_secrets(s.get("secrets", []))
    return items


def parse_macos(text: str) -> list[dict[str, Any]]:
    s = _sections(text)
    h = _kv(s.get("host", []))
    boot = int(h["boot"]) if h.get("boot", "").isdigit() else None
    items: list[dict[str, Any]] = [{"kind": "machine", "key": "machine", "name": h.get("name", "?"), "detail": {
        "alias": h.get("alias"), "os": h.get("os"), "model": h.get("model"), "chip": h.get("chip"), "cpus": int(h["cpus"]) if h.get("cpus", "").isdigit() else None,
        "mem_gb": _gb(h.get("mem")), "disk_total_gb": _gb(h.get("disk_total")), "disk_used_gb": _gb(h.get("disk_used")),
        "uptime_days": round((datetime.now(timezone.utc).timestamp() - boot) / 86400, 1) if boot else None}}]
    loaded = {}
    for ln in s.get("loaded", []):
        p = ln.split("|")
        if len(p) == 3:
            loaded[p[2]] = {"pid": p[0] if p[0] != "-" else None, "last_exit": p[1]}
    for ln in s.get("agents", []):
        p = ln.split("|")
        if len(p) < 2 or not p[1]:
            continue
        scope, label, prog = p[0], p[1], p[2] if len(p) > 2 else ""
        st = loaded.get(label)
        state = ("running" if st and st["pid"] else "loaded" if st else "not-loaded") if scope == "user" else "system"
        items.append({"kind": "service", "key": f"launchd:{label}", "name": label, "detail": {
            "type": "launchd", "scope": scope, "program": prog, "state": state, "last_exit": st["last_exit"] if st else None, "vendor": bool(VENDOR_RE.match(label))}})
    for ln in s.get("brew", []):
        p = ln.split("|")
        if p and p[0]:
            items.append({"kind": "service", "key": f"brew:{p[0]}", "name": p[0], "detail": {"type": "brew", "state": p[1] if len(p) > 1 else ""}})
    for ln in s.get("containers", []):
        p = ln.split("|")
        if len(p) >= 4 and p[0]:
            items.append({"kind": "container", "key": p[0], "name": p[0], "detail": {"image": p[1], "state": p[2], "status": p[3], "ports": p[4] if len(p) > 4 else ""}})
    seen = set()
    for ln in s.get("listen", []):
        addr, _, proc = ln.partition("|")
        port = _port(addr)
        if port and (port, proc) not in seen:
            seen.add((port, proc))
            items.append({"kind": "port", "key": f"{port}/{proc}", "name": str(port), "detail": {"port": port, "process": proc.replace("\\x20", " "), "bind": _bind(addr)}})
    for r in parse_tunnels(s.get("tunnel", [])):
        items.append({"kind": "route", "key": r["hostname"], "name": r["hostname"], "detail": {"service": r["service"], "tunnel": r["file"]}})
    for ln in s.get("repos", []):
        p = ln.split("|")
        if p and p[0]:
            items.append({"kind": "repo", "key": p[0], "name": p[0], "detail": {
                "remote": clean_url(p[1]) if len(p) > 1 else "", "last_commit": p[2] if len(p) > 2 else "", "dirty_files": int(p[3]) if len(p) > 3 and p[3].isdigit() else 0,
                "branch": p[4] if len(p) > 4 else ""}})
    items += parse_secrets(s.get("secrets", [])) + parse_keychain(s.get("keychain", []))
    return items


def _win_json(text: str) -> dict[str, Any]:
    start = text.find("{")
    if start < 0:
        raise CollectError(f"Windows 那边没回 JSON：{text[:200]}")
    return json.loads(text[start:])


def windows_parts(text: str) -> dict[str, dict[str, Any]]:
    """Windows 脚本 parts 里各分区的状态。"""
    raw = _win_json(text).get("parts") or {}
    return _combine("windows", {k: {"ok": True} if v.get("ok") is True else {"ok": False, "error": _reason(v.get("error")) or "出错了"}
                                for k, v in raw.items() if isinstance(v, dict)})


def parse_windows(text: str) -> list[dict[str, Any]]:
    d = _win_json(text)
    h = d.get("host") or {}
    disks = d.get("disks") or []
    items: list[dict[str, Any]] = [{"kind": "machine", "key": "machine", "name": h.get("name") or "?", "detail": {
        "os": h.get("os"), "version": h.get("version"), "model": h.get("model"), "chip": (h.get("cpu") or "").strip(), "cpus": h.get("cpus"), "mem_gb": _gb(h.get("mem")),
        "gpus": [g.get("name") for g in (d.get("gpus") or []) if g.get("name")],
        "disks": [{"id": x.get("id"), "total_gb": _gb(x.get("size")), "free_gb": _gb(x.get("free"))} for x in disks],
        "disk_total_gb": round(sum(_gb(x.get("size")) or 0 for x in disks), 1), "disk_used_gb": round(sum((_gb(x.get("size")) or 0) - (_gb(x.get("free")) or 0) for x in disks), 1),
        "boot": h.get("boot")}}]
    for x in d.get("services") or []:
        items.append({"kind": "service", "key": f"win:{x.get('name')}", "name": x.get("display") or x.get("name"), "detail": {"type": "windows", "service": x.get("name"), "start": x.get("start"), "state": "running"}})
    for x in d.get("tasks") or []:
        items.append({"kind": "timer", "key": f"task:{x.get('path')}{x.get('name')}", "name": x.get("name"), "detail": {"type": "scheduled-task", "path": x.get("path"), "state": x.get("state")}})
    seen = set()
    for x in d.get("listen") or []:
        port, proc = x.get("port"), x.get("proc") or ""
        if port and (port, proc) not in seen:
            seen.add((port, proc))
            items.append({"kind": "port", "key": f"{port}/{proc}", "name": str(port), "detail": {"port": port, "process": proc, "bind": _bind(f"{x.get('addr')}:{port}")}})
    return items


def parse_github(text: str) -> list[dict[str, Any]]:
    return [{"kind": "repo", "key": r["name"], "name": r["name"], "detail": {
        "visibility": (r.get("visibility") or "").lower(), "pushed_at": r.get("pushedAt"), "description": (r.get("description") or "")[:200],
        "archived": r.get("isArchived"), "fork": r.get("isFork"), "url": r.get("url"), "language": (r.get("primaryLanguage") or {}).get("name")}}
        for r in json.loads(text)]


PROVIDERS = [("gpt-image", "OpenAI 图像"), ("gpt-oss", "gpt-oss（开源）"), ("gcp-gemini", "Google Cloud（Gemini）"), ("vertex-", "Vertex AI"),
             ("gemini", "Google Gemini"), ("claude", "Anthropic Claude"), ("codex", "OpenAI Codex"), ("gpt-", "OpenAI GPT"), ("grok", "xAI Grok"),
             ("trae-", "Trae（字节）")]


def parse_models(models: list[str]) -> list[dict[str, Any]]:
    groups: dict[str, list[str]] = {}
    for m in models:
        name = next((label for prefix, label in PROVIDERS if m.startswith(prefix)), "其他")
        groups.setdefault(name, []).append(m)
    return [{"kind": "model_provider", "key": k, "name": k, "detail": {"models": len(v), "sample": sorted(v)[:8]}} for k, v in sorted(groups.items())]


async def _run(cmd: list[str], stdin: str | None = None, timeout: float = 90) -> str:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin.encode() if stdin is not None else None), timeout)
    except asyncio.TimeoutError as exc:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        raise CollectError(f"{timeout:.0f} 秒没回") from exc
    except asyncio.CancelledError:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        raise
    text = out.decode("utf-8", "replace")
    if proc.returncode not in (0, None) and not text.strip():
        msg = "\n".join(ln for ln in err.decode("utf-8", "replace").splitlines() if "post-quantum" not in ln and not ln.startswith("**"))
        raise CollectError(msg.strip()[:300] or f"退出码 {proc.returncode}")
    return text


SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=10"]


async def collect(source: str, local: set[str], models_fn=None) -> dict[str, Any]:
    """采一个来源。local 里的来源在本机直接跑，其余走 ssh。返回 {source, via, collected_at, items, partitions}：partitions 是各分区采全了没有。"""
    platform, host = SOURCES[source]
    via = "本机" if source in local or host is None else f"ssh {host}"
    if platform in ("linux", "macos"):
        script = LINUX if platform == "linux" else MACOS
        cmd = ["bash", "-s"] if source in local or host is None else SSH + [host, "bash", "-s"]
        text = await _run(cmd, script)
        if "@@end" not in text:
            raise CollectError(f"脚本没跑完：{text[-200:]}")
        items = parse_linux(text) if platform == "linux" else parse_macos(text)
        parts = script_parts(platform, text)
    elif platform == "windows":
        enc = base64.b64encode(WINDOWS.encode("utf-16-le")).decode()
        text = await _run(SSH + [host, "powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc], timeout=120)
        items = parse_windows(text)
        parts = windows_parts(text)
    elif platform == "github":
        text = await _run(["gh", "repo", "list", "--limit", str(GITHUB_LIMIT), "--json", "name,visibility,pushedAt,description,isArchived,isFork,url,primaryLanguage"])
        items = parse_github(text)
        parts = {"repos": {"ok": False, "error": f"列到了上限 {GITHUB_LIMIT} 个，可能没列全"} if len(items) >= GITHUB_LIMIT else {"ok": True}}
    elif platform == "cpa":
        if models_fn is None:
            raise CollectError("要在 OCI 上跑（用管家配的 key）")
        items = parse_models(await models_fn())
        parts = {"models": {"ok": True} if items else {"ok": False, "error": "网关没返回任何模型"}}
    else:
        raise CollectError(f"不认识的来源 {source}")
    return {"source": source, "via": via, "collected_at": datetime.now(timezone.utc).isoformat(), "items": items, "partitions": parts}


def _clean_parts(parts: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(parts, dict):
        return {}
    return {str(k)[:40]: {"ok": True} if isinstance(v, dict) and v.get("ok") is True else
            {"ok": False, "error": _reason(v.get("error") if isinstance(v, dict) else "") or "出错了"} for k, v in list(parts.items())[:30]}


async def ingest(conn: asyncpg.Connection, batch: dict[str, Any]) -> dict[str, Any]:
    """一个来源的一次采集写进清单。
    - 这个来源已经有同时或更晚采的批次入库了：不改任何状态，返回 rejected 说明原因（延迟到的、重发的）。
    - 整批失败（连不上）：只记一笔，清单不动。
    - 带分区状态的：只更新采全的分区里看到的条目；采全的分区里这次没看到的记一次缺失（missing_since），连续 GONE_AFTER 次才标 gone_at。
      没采全或没报告的分区原样不动，last_seen 留着最后一次真看到的时间。
    - 旧版采集器的（没有 partitions）：覆盖范围不明，只更新看到的，不记缺失。"""
    src, at = batch["source"], datetime.fromisoformat(batch["collected_at"])
    at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    platform = SOURCES[src][0]
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('inventory:' || $1))", src)  # 同一来源的两次写库排队
        prev = await conn.fetchval("SELECT collected_at FROM inventory_runs WHERE source=$1", src)
        if prev is not None and at <= prev:
            return {"rejected": f"已有 {prev.isoformat()} 采的批次，这批是 {at.isoformat()} 采的，{'一样' if at == prev else '更早'}，不改状态"}
        if at > datetime.now(timezone.utc) + FUTURE_SLACK:  # 时钟错了的批次一旦入库，后面正常的全会被当成旧的
            return {"rejected": f"这批的采集时间 {at.isoformat()} 比现在晚，采集端的时钟可能不对，不改状态"}
        if batch.get("error"):
            err = _reason(batch["error"]) or "出错了"
            await conn.execute("""INSERT INTO inventory_runs(source, collected_at, ok, error, via) VALUES ($1, $2, false, $3, $4)
                                  ON CONFLICT (source) DO UPDATE SET collected_at=EXCLUDED.collected_at, ok=false, error=EXCLUDED.error, via=EXCLUDED.via, partitions=NULL""",
                               src, at, err, batch.get("via", ""))
            return {"error": err}
        parts = None if batch.get("partitions") is None else _clean_parts(batch["partitions"])
        complete = None if parts is None else {p for p, st in parts.items() if st["ok"]}
        counts: dict[str, Any] = {}
        for it in batch["items"]:
            key = str(it["key"])[:300]
            if complete is not None and partition_of(platform, it["kind"], key) not in complete:
                continue
            counts[it["kind"]] = counts.get(it["kind"], 0) + 1
            await conn.execute(
                """INSERT INTO inventory(source, kind, key, name, detail, first_seen, last_seen) VALUES ($1, $2, $3, $4, $5, $6, $6)
                   ON CONFLICT (source, kind, key) DO UPDATE SET name=EXCLUDED.name, detail=EXCLUDED.detail, last_seen=EXCLUDED.last_seen,
                     gone_at=NULL, missing_since=NULL, miss_count=0""",
                src, it["kind"], key, str(it["name"])[:200], it.get("detail") or {}, at)
        missing = gone = 0
        if complete:
            rows = await conn.fetch("SELECT id, kind, key FROM inventory WHERE source=$1 AND gone_at IS NULL AND last_seen < $2", src, at)
            ids = [r["id"] for r in rows if partition_of(platform, r["kind"], r["key"]) in complete]
            if ids:
                marked = await conn.fetch(
                    """UPDATE inventory SET miss_count=miss_count + 1, missing_since=COALESCE(missing_since, $2),
                         gone_at=CASE WHEN miss_count + 1 >= $3 THEN $2 END WHERE id = ANY($1) RETURNING gone_at""", ids, at, GONE_AFTER)
                gone = sum(1 for r in marked if r["gone_at"] is not None)
                missing = len(marked) - gone
        await conn.execute("""INSERT INTO inventory_runs(source, collected_at, ok, error, counts, via, partitions) VALUES ($1, $2, true, '', $3, $4, $5)
                              ON CONFLICT (source) DO UPDATE SET collected_at=EXCLUDED.collected_at, ok=true, error='', counts=EXCLUDED.counts, via=EXCLUDED.via,
                                partitions=EXCLUDED.partitions""",
                           src, at, counts, batch.get("via", ""), parts)
    counts.update(missing=missing, gone=gone)
    if parts:
        skipped = [p for p, st in parts.items() if not st["ok"]]
        if skipped:
            counts["skipped"] = skipped
    return counts


async def collect_many(sources: list[str], local: set[str], models_fn=None) -> list[dict[str, Any]]:
    async def one(src: str) -> dict[str, Any]:
        try:
            return await collect(src, local, models_fn)
        except (CollectError, OSError, ValueError) as exc:
            platform, host = SOURCES[src]
            return {"source": src, "via": "本机" if src in local or host is None else f"ssh {host}", "collected_at": datetime.now(timezone.utc).isoformat(),
                    "error": str(exc) or type(exc).__name__, "items": []}
    return list(await asyncio.gather(*[one(s) for s in sources]))


# 采集失败原因给人看的说法：页面上原来直接贴「failed to connect to the docker API at unix:///…docker.sock」这类原文。
# 原文留在 raw 里（悬停可看），error 换成一句人话；认不出的保持原样。
_PLAIN = [
    (re.compile(r"docker (API|daemon)|docker\.sock|orbstack", re.I), "Docker 没开"),
    (re.compile(r"podman", re.I), "Podman 没开"),
    (re.compile(r"Illegal byte sequence", re.I), "进程名里有读不了的字符"),
    (re.compile(r"免密 sudo|sudo: .*password|a password is required", re.I), "缺少读取权限（要免密 sudo）"),
    (re.compile(r"Permission denied \(publickey", re.I), "这台机器拒绝了登录"),
    (re.compile(r"timed out|Could not resolve|Connection refused|No route to host|Network is unreachable|Connection closed", re.I), "这台机器连不上"),
    (re.compile(r"Failed to connect to bus", re.I), "读不了用户级服务"),
]


def plain_reason(error: str | None) -> str:
    e = str(error or "").strip()
    for rx, plain in _PLAIN:
        if rx.search(e):
            return plain
    return e


def _plain_parts(parts: Any) -> Any:
    if isinstance(parts, str):
        parts = json.loads(parts)
    if not isinstance(parts, dict):
        return parts
    return {k: (v | {"error": plain_reason(v.get("error")), "raw": v.get("error")} if isinstance(v, dict) and not v.get("ok") else v) for k, v in parts.items()}


async def snapshot(conn: asyncpg.Connection) -> dict[str, Any]:
    """页面和管家看的：每个来源最近一次采集（partitions 是各分区采全没有，None 是旧版采集器），现在还在的条目（missing_since 有值的是待确认），
    待确认的（missing：最近一次完整采集没看到），最近 7 天确认消失的（gone：连续两次完整采集都没看到）。"""
    runs = {r["source"]: {"collected_at": r["collected_at"].isoformat(), "ok": r["ok"], "error": plain_reason(r["error"]), "raw": r["error"],
                          "counts": r["counts"], "via": r["via"], "partitions": _plain_parts(r["partitions"])}
            for r in await conn.fetch("SELECT * FROM inventory_runs")}
    rows = await conn.fetch("""SELECT source, kind, key, name, detail, first_seen, last_seen, missing_since FROM inventory WHERE gone_at IS NULL
                               ORDER BY source, kind, name""")
    gone = await conn.fetch("SELECT source, kind, name, last_seen, gone_at FROM inventory WHERE gone_at > now() - interval '7 days' ORDER BY gone_at DESC LIMIT 50")
    by: dict[str, dict[str, list[dict[str, Any]]]] = {}
    missing = []
    for r in rows:
        since = r["missing_since"].isoformat() if r["missing_since"] else None
        by.setdefault(r["source"], {}).setdefault(r["kind"], []).append(
            {"key": r["key"], "name": r["name"], "detail": r["detail"], "first_seen": r["first_seen"].isoformat(), "last_seen": r["last_seen"].isoformat(),
             "missing_since": since})
        if since:
            missing.append({"source": r["source"], "kind": r["kind"], "name": r["name"], "last_seen": r["last_seen"].isoformat(), "missing_since": since})
    missing.sort(key=lambda m: m["missing_since"], reverse=True)
    return {"labels": dict(LABELS), "part_labels": PART_LABELS, "runs": runs, "items": by, "missing": missing[:50],
            "gone": [{"source": r["source"], "kind": r["kind"], "name": r["name"], "last_seen": r["last_seen"].isoformat(), "gone_at": r["gone_at"].isoformat()}
                     for r in gone]}


def without_secrets(snap: dict[str, Any], why: str) -> dict[str, Any]:
    """给没有封存权限的调用方看的清单：去掉密钥位置（kind=secret 的条目，待确认和已消失里的也去掉），标明为什么少了。
    各来源 counts 里的密钥个数留着：只是个数，不是位置。"""
    items = {src: {k: v for k, v in kinds.items() if k != "secret"} for src, kinds in snap["items"].items()}
    return snap | {"items": items,
                   "missing": [m for m in snap["missing"] if m["kind"] != "secret"],
                   "gone": [g for g in snap["gone"] if g["kind"] != "secret"],
                   "withheld": {"secret": why}}


def secrets_overview(snap: dict[str, Any], source: str | None = None, owner: str | None = None) -> dict[str, Any]:
    """密钥清单：每把密钥放在哪台机器的哪个文件或钥匙串条目、归哪个服务、权限和改动日期。只有位置，没有值。
    loose 是文件权限让别的用户也读得到，backups 是备份副本（密钥多留了一份）。owner 按服务或项目名筛，大小写不分、包含就算。"""
    want = (owner or "").strip().lower()
    items, by_source, loose, backups = [], {}, [], 0
    for src, kinds in snap["items"].items():
        if source and src != source:
            continue
        for x in kinds.get("secret", []):
            d = x["detail"]
            if want and want not in f"{d.get('owner') or ''} {x['name']}".lower():
                continue
            by_source[src] = by_source.get(src, 0) + 1
            row = {"machine": src, "name": x["name"], "at": d.get("path") or f"钥匙串：{d.get('service')}", "owner": d.get("owner"), "type": d.get("type"),
                   **{k: d[k] for k in ("mode", "modified", "vars") if d.get(k)}, **{k: True for k in ("loose", "backup") if d.get(k)},
                   **({"missing_since": x["missing_since"]} if x.get("missing_since") else {})}
            items.append(row)
            if d.get("loose"):
                loose.append({"machine": src, "at": row["at"], "mode": d.get("mode")})
            backups += bool(d.get("backup"))
    runs = {s: {"collected_at": r["collected_at"], "complete": bool(r["ok"]) and all((r.get("partitions") or {}).get(p, {}).get("ok") for p in ("secrets", "keychain")
                                                                                  if p in PARTS[SOURCES[s][0]])}
            for s, r in snap["runs"].items() if s in SOURCES and "secrets" in PARTS[SOURCES[s][0]] and (not source or s == source)}
    return {"total": len(items), "by_machine": by_source, "loose": loose, "backups": backups, "runs": runs, "items": items,
            "note": "只有位置和元数据，没有任何密钥的值。runs 里 complete=false 的机器这次没采全，显示的是上次看到的；Windows（home）还没采。"}


def _host(v: str) -> str:
    return re.sub(r"^https?://", "", (v or "").strip().lower()).split("/")[0].split(":")[0]


def mark_registered(snap: dict[str, Any], services: list[dict[str, Any]]) -> dict[str, Any]:
    """对外域名和年轮里登记过的服务地址对一下：登记过的标上是哪个服务，没登记的单独数出来。"""
    by_host: dict[str, str] = {}
    for svc in services:
        for e in svc.get("endpoints", []):
            by_host.setdefault(_host(e), svc["name"])
    missing = []
    for src, kinds in snap["items"].items():
        for r in kinds.get("route", []):
            r["registered"] = by_host.get(_host(r["name"]))
            if not r["registered"]:
                missing.append({"source": src, "hostname": r["name"], "service": r["detail"].get("service")})
    snap["unregistered_routes"] = missing
    return snap
