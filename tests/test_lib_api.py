"""前端 api() 遇到网关错误（部署重启时 Cloudflare 回的 502/52x）：读数据悄悄重试，写数据不重试，报错用人话。
2026-11-15 体验审查：日历页把 Cloudflare 的英文原文弹成红条。逻辑在 static/lib.js，这里用 node 直接跑。"""

import subprocess
from pathlib import Path


def test_api_retries_gateway_errors_and_speaks_plainly():
    r = subprocess.run(["node", str(Path(__file__).parent / "lib_api_gateway_check.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
