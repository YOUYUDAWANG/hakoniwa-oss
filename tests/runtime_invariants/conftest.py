"""运行时不变量测试夹具与标记注册（仅作用于 tests/runtime_invariants/ 作用域，不干扰常规测试夹具）。"""

from __future__ import annotations

from typing import Any

import pytest

from tests.runtime_invariants._pg_runtime import (
    PgRuntime,
    close_shared_pg_runtime,
    get_pg_runtime,
)


def pytest_configure(config: pytest.Config) -> None:
    for mark, desc in (
        ("locked_regression", "已通过并长期守住的运行时回归不变量，重构拆墙严禁回退"),
        ("wave0_target", "Wave 0 修复的现网不变量护栏"),
        ("wave1_target", "Wave 1 修复的跨机租约/boot_id/steer/幂等不变量护栏"),
        ("wave2_target", "Wave 2 修复的跨线程 _meta/卡片归属/洁净浏览器护栏"),
    ):
        config.addinivalue_line("markers", f"{mark}: {desc}")


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    del session, exitstatus
    close_shared_pg_runtime()


@pytest.fixture(scope="session")
def pg_runtime() -> Any:
    yield get_pg_runtime()


@pytest.fixture()
def rt_clean(pg_runtime: PgRuntime) -> PgRuntime:
    pg_runtime.reset()
    return pg_runtime
