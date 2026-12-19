"""Exercises the real workspace code with synthetic sessions and no live chat."""
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("name", [
    "space_workshop_draft_scope_behavior",
    "space_workshop_changes",
    "space_workshop_commissions",
    "space_workshop_session",
    "space_workshop_desk_behavior",
])
def test_workshop_browser(name):
    task = Path(__file__).with_name(name + ".mjs")
    result = subprocess.run(["node", str(task)], capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stdout + result.stderr
