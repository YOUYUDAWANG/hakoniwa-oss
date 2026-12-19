"""可关闭的本地离开摘要：只读现有后台活动，不写聊天。"""

from pathlib import Path
import subprocess


def test_ask_away_digest_uses_verified_work_and_local_watermarks():
    r = subprocess.run(["node", str(Path(__file__).with_name("ask_away_digest.mjs"))], capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stdout + r.stderr
