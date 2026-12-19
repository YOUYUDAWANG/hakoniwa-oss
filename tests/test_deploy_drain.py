"""部署前排空在途生图（deploy/apply.sh 2.5 步）。

回归（2026-12-06）：一晚连续部署，6 张曲绘在开画 5 秒时被重启掐断，3 张画了 108～152 秒仍被掐断。
原因一：检查时没有在画的图就不写暂停标记，换代码、装依赖、迁移那几十秒里又认领了新单；
原因二：最多只等 90 秒，而近 3 天九成的图要 118 秒、最慢 186 秒。
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from hakoniwa import atelier

APPLY = Path(__file__).resolve().parents[1] / "deploy" / "apply.sh"


def _drain_snippet() -> str:
    src = APPLY.read_text(encoding="utf-8")
    start = src.index("clear_drain_mark() {")
    end = src.index("\ndrain_active_art\n", start)
    return src[start:end]


def _run_drain(tmp_path: Path, in_flight: str) -> Path:
    mark = tmp_path / ".draining"
    script = "\n".join((
        "set -u",
        f'DRAIN_MARK="{mark}"',
        "DRAIN_WAIT=0 DRAIN_POLL=1",
        f'as_db() {{ echo "{in_flight}"; }}',
        _drain_snippet(),
        "trap - EXIT",
        "drain_active_art",
    ))
    subprocess.run(["bash", "-c", script], check=True, capture_output=True, timeout=30)
    return mark


def test_deploy_pauses_new_draws_even_when_nothing_is_drawing(tmp_path):
    assert _run_drain(tmp_path, "0").exists()


def test_deploy_pauses_new_draws_while_waiting_for_in_flight(tmp_path):
    assert _run_drain(tmp_path, "2").exists()


def test_deploy_waits_as_long_as_an_image_request_can_take():
    m = re.search(r'DRAIN_WAIT="\$\{HAKONIWA_DRAIN_WAIT:-(\d+)\}"', APPLY.read_text(encoding="utf-8"))
    assert m and int(m.group(1)) >= atelier.GATEWAY_TIMEOUT
