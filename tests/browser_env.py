"""界面测试要的浏览器在哪：Mac 上用装着的 Chrome，服务器（cloud_server）上用 playwright 带的 chromium。

2026-11-13 以前这些测试只认 Mac 上的 Chrome，别处一律跳过。合并上线的检查是在 cloud_server 上跑的，又要求零跳过，
于是改到音乐界面的改动一条都上不了线（第 9 份 107 条全过，只因 2 条跳过被拦下）。
各个 *.mjs 脚本本来就写了「Mac 的 Chrome 不在就用 playwright 自带的」，差的只是这里的判断。"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

MAC_CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def playwright_chromium() -> Path | None:
    found = sorted((Path.home() / ".cache" / "ms-playwright").glob("chromium-*/chrome-linux/chrome"))
    return found[-1] if found else None


HAVE_BROWSER = shutil.which("node") is not None and (MAC_CHROME.exists() or playwright_chromium() is not None)
needs_browser = pytest.mark.skipif(not HAVE_BROWSER, reason="要 node 和一个浏览器（Mac 的 Chrome 或 playwright 的 chromium）")
