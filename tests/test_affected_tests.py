"""发版只跑受影响的测试（用户 2026-11-12 定的，年轮 ref），所以挑漏了就等于没测。

2026-11-15 全量里悄悄红了 5 个测试，引入它们的提交一个都没挑中对应测试（年轮 ref）。
下面先用当时漏挑的真实改动把挑选规则钉住，再在一个小的假仓库里把每条规则单独验一遍。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hakoniwa import affected_tests

REPO = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("changed", "must_pick"),
    [
        # d5e8ba7 改了 gcal.py：test_flow 直接 import gcal，里面有 test_calendar_sync_invites_reminders_and_agenda
        ("hakoniwa/gcal.py", "tests/test_flow.py"),
        # d265b8b 改了 brain/llm.py：attachments 用 llm 认图，test_attachments_vision 是 attachments 自己的测试
        ("hakoniwa/brain/llm.py", "tests/test_attachments_vision.py"),
        # c4d3d51 改了 cellar.py：test_fx 直接 import cellar
        ("hakoniwa/cellar.py", "tests/test_fx.py"),
        # 94d014a 改了数字键（space-shortcuts.js）：space_fill_viewport.mjs 从 space-shell.js 起把新空间跑一遍，space-shell.js import 了 space-shortcuts.js
        ("hakoniwa/static/space/space-shortcuts.js", "tests/test_space_fill.py"),
        # ea6cecc 改了整页对话（当时是 talk-view.js，11-16 随旧页删了；现在的整页对话是 ask-view.js）：同上，space-shell.js 里 import 了它
        ("hakoniwa/static/space/ask-view.js", "tests/test_space_fill.py"),
        # 只改浏览器脚本：挑用 node 调起它的那个 pytest
        ("tests/space_fill_viewport.mjs", "tests/test_space_fill.py"),
    ],
    ids=["d5e8ba7-gcal", "d265b8b-llm", "c4d3d51-cellar", "94d014a-shortcuts", "ea6cecc-ask-view", "mjs-only"],
)
def test_changes_that_once_slipped_through_now_pick_their_tests(changed, must_pick):
    assert must_pick in affected_tests.select_tests_for_paths(REPO, [changed])


def test_selection_stays_far_from_the_full_suite():
    total = len(list((REPO / "tests").glob("test_*.py")))
    for changed in (
        "hakoniwa/gcal.py",
        "hakoniwa/brain/llm.py",
        "hakoniwa/static/space/space-shortcuts.js",
        "hakoniwa/static/space/space.css",
        "hakoniwa/static/lib.js",
        "hakoniwa/db.py",
    ):
        picked = affected_tests.select_tests_for_paths(REPO, [changed])
        assert len(picked) <= total * 0.25, (changed, len(picked))
        assert not set(picked) & affected_tests.SLOW_BROWSER_SUITES, changed
    # 基础设施模块（几十个测试都 import 它）只跑映射表里的，不按 import 扩
    assert affected_tests.select_tests_for_paths(REPO, ["hakoniwa/server.py"]) == [
        "tests/test_backend_integrity.py",
        "tests/test_server.py",
    ]


def _write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


@pytest.fixture
def toy_repo(tmp_path):
    r = tmp_path
    _write(r, "hakoniwa/__init__.py", "")
    _write(r, "hakoniwa/leaf.py", "def f():\n    return 1\n")
    _write(r, "hakoniwa/user.py", "from .leaf import f\n")
    _write(r, "hakoniwa/other.py", "x = 1\n")
    _write(r, "hakoniwa/static/space/entry.js", "import { a } from './mid.js'\nconst css = '/static/space/look.css'\n")
    _write(r, "hakoniwa/static/space/mid.js", "export const a = await import('./leaf.js')\n")
    _write(r, "hakoniwa/static/space/leaf.js", "export const b = 1\n")
    _write(r, "hakoniwa/static/space/look.css", "body{}\n")
    _write(r, "hakoniwa/static/space/alone.js", "export const c = 1\n")
    tests = {
        # 函数里延迟 import
        "tests/test_lazy.py": "def test_x():\n    from hakoniwa.leaf import f\n    assert f()\n",
        # 用字符串点名模块
        "tests/test_patch.py": "def test_x(monkeypatch):\n    monkeypatch.setattr('hakoniwa.leaf.f', lambda: 2)\n",
        # 只在注释里提到，不算
        "tests/test_comment.py": "# 和 hakoniwa.leaf 无关\ndef test_x():\n    pass\n",
        # user 用到了 leaf：user 自己的测试也挑上
        "tests/test_user_flow.py": "from hakoniwa import user\n",
        # 别的模块的测试，import 了 user 但不是 user 的专属测试
        "tests/test_other.py": "from hakoniwa import other, user\n",
        # 浏览器脚本从 entry.js 起跑整条链
        "tests/test_entry_browser.py": "import subprocess\nsubprocess.run(['node', str(HERE / 'entry_check.mjs')])\n",
        # 只读 entry.js 的文本做断言，只依赖 entry.js 本身
        "tests/test_entry_text.py": "SRC = SPACE / 'entry.js'\n",
        # 文件名只是列表里的假数据（像 test_devloop 的 files_changed），不算引用
        "tests/test_fake_diff.py": "case = dict(files_changed=['hakoniwa/static/space/entry.js', 'tests/entry_check.mjs'])\n",
        "tests/entry_check.mjs": "import './shared_harness.mjs'\n",
        "tests/shared_harness.mjs": "const html = `<script type=module src=\"/static/space/entry.js\"></script>`\n",
    }
    for rel, text in tests.items():
        _write(r, rel, text)
    return r


def test_python_changes_follow_imports(toy_repo):
    picked = affected_tests.select_tests_for_paths(toy_repo, ["hakoniwa/leaf.py"])
    assert "tests/test_lazy.py" in picked
    assert "tests/test_patch.py" in picked
    assert "tests/test_user_flow.py" in picked
    assert "tests/test_comment.py" not in picked
    assert "tests/test_other.py" not in picked


def test_module_name_used_only_as_log_text_does_not_select_that_test(toy_repo):
    """断言里的模块名是文本，不是引用。

    tests/test_devloop.py 写着 assert "hakoniwa.affected_tests" not in chunk，用来确认别的项目的门禁日志
    没有箱庭的挑选器。把它当成 import 的话，改 hakoniwa/affected_tests.py（部署脚本和它一起改）会把
    要数据库的 test_devloop 选进来，tests/test_deploy_script.py 里「只改部署脚本、不要数据库」就失败。
    """
    _write(
        toy_repo,
        "tests/test_mention.py",
        "def test_log_has_no_picker():\n"
        "    assert 'hakoniwa.leaf' not in log\n"
        "    assert \"hakoniwa.leaf.f\" not in chunk\n",
    )
    picked = affected_tests.select_tests_for_paths(toy_repo, ["hakoniwa/leaf.py"])
    assert "tests/test_mention.py" not in picked
    assert "tests/test_patch.py" in picked   # setattr("hakoniwa.leaf.f") 仍算引用


def test_static_changes_follow_the_import_chain_only_for_scripts_that_run_it(toy_repo):
    leaf = affected_tests.select_tests_for_paths(toy_repo, ["hakoniwa/static/space/leaf.js"])
    assert "tests/test_entry_browser.py" in leaf      # entry.js → mid.js → 动态 import leaf.js
    assert "tests/test_entry_text.py" not in leaf     # 只读 entry.js 的文本
    css = affected_tests.select_tests_for_paths(toy_repo, ["hakoniwa/static/space/look.css"])
    assert "tests/test_entry_browser.py" in css       # entry.js 里写着 '/static/space/look.css'
    entry = affected_tests.select_tests_for_paths(toy_repo, ["hakoniwa/static/space/entry.js"])
    assert {"tests/test_entry_browser.py", "tests/test_entry_text.py"} <= set(entry)
    assert "tests/test_fake_diff.py" not in entry
    alone = affected_tests.select_tests_for_paths(toy_repo, ["hakoniwa/static/space/alone.js"])
    assert "tests/test_entry_browser.py" not in alone


def test_unreadable_symlinked_asset_dir_does_not_break_selection(toy_repo, tmp_path_factory, monkeypatch):
    # 线上 hakoniwa/static/nijika 是指向网盘挂载的软链，挂载断了一 stat 就是 Input/output error（2026-11-15 部署后实测）
    outside = tmp_path_factory.mktemp("s10")
    (outside / "elsewhere.js").write_text("export const x = 1\n", encoding="utf-8")
    broken_dir = toy_repo / "hakoniwa/static/nijika"
    broken_dir.symlink_to(outside, target_is_directory=True)
    real_stat = Path.stat

    def broken_mount(self, *args, **kwargs):
        if self == broken_dir or broken_dir in self.parents:
            raise OSError(5, "Input/output error", str(self))
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", broken_mount)
    picked = affected_tests.select_tests_for_paths(toy_repo, ["hakoniwa/static/space/leaf.js"])
    assert "tests/test_entry_browser.py" in picked
    index = affected_tests._RepoIndex(toy_repo)
    index._build_static()
    assert not any("nijika" in rel for rel in index.static)


def test_browser_script_changes_pick_the_pytest_that_runs_them(toy_repo):
    # 改了被 entry_check.mjs 引用的共用脚本，也要挑到调起 entry_check.mjs 的 pytest
    picked = affected_tests.select_tests_for_paths(toy_repo, ["tests/shared_harness.mjs"])
    assert picked == ["tests/test_entry_browser.py"]


def test_backend_standard_guard_runs_whatever_changed(tmp_path, monkeypatch, capsys):
    """后端规范的守门测试不靠「挑中」：改了哪儿都跑（2026-11-15）。新写的第二套实现所在的文件多半挑不中它。"""
    guard = "tests/test_backend_standard.py"
    assert guard in affected_tests.ALWAYS_RUN and (REPO / guard).is_file()
    # 开源边界的守门（2026-11-17，AGENTS.md「开源边界」）也是改了哪儿都跑：新加的个人内容可能在任何一个核心文件里
    assert "tests/test_open_source_boundary.py" in affected_tests.ALWAYS_RUN
    assert affected_tests.with_always_run(REPO, ["tests/test_music.py"]) == sorted([*affected_tests.ALWAYS_RUN, "tests/test_music.py"])
    assert affected_tests.with_always_run(tmp_path, ["tests/test_music.py"]) == ["tests/test_music.py"]   # 文件不在就不带

    # 命令行输出（push.sh、派活脚本、合并脚本读的就是它）里也带着
    monkeypatch.setattr(affected_tests, "collect_changed_files", lambda *a, **k: ["hakoniwa/static/space/music-parts.js"])
    assert affected_tests.main(["--repo", str(REPO)]) == 0
    assert guard in capsys.readouterr().out.splitlines()
    # 它不连库：不会因为带上它就要求配测试库
    assert affected_tests.tests_need_database(REPO, [guard]) is False


def test_deploy_gate_picks_only_the_necessary_tests_by_default(monkeypatch, capsys):
    """用户 2026-11-15：「就只要做这种必要的测试 非必要的测试都一概不做」。上线门禁默认只挑改到的东西自己的测试，
    不顺着引用关系连带；原来那套要加 --wide。当天一次只改额度条的上线挑了 22 个文件跑了三分半。"""
    quota_fix = ["hakoniwa/observatory.py", "hakoniwa/static/space/observatory-view.js", "hakoniwa/static/space/space-api.js",
                 "hakoniwa/static/space/space.css", "tests/test_quotas.py"]
    need = affected_tests.select_necessary(REPO, quota_fix)
    assert need == ["tests/test_observatory.py", "tests/test_quotas.py"]          # 模块同名的测试 + 这次动过的测试
    assert len(affected_tests.select_tests_for_paths(REPO, quota_fix)) > 10        # 连带的那套还在，挑得多得多

    # 没有同名测试的模块：取映射表里登记的第一个，改了就至少有一个测试在看
    assert affected_tests.select_necessary(REPO, ["hakoniwa/brain/schedule.py"]) == [affected_tests.BRAIN_MAP["schedule"][0]]
    # 迁移：带一个最小的带库测试把迁移实际跑一遍；部署脚本：它自己的测试
    assert affected_tests.select_necessary(REPO, ["hakoniwa/migrations/001_init.sql"]) == [affected_tests.MIGRATION_SMOKE]
    assert affected_tests.tests_need_database(REPO, [affected_tests.MIGRATION_SMOKE]) is True
    assert affected_tests.select_necessary(REPO, ["deploy/push.sh"]) == ["tests/test_deploy_script.py"]
    assert affected_tests.select_necessary(REPO, ["deploy/hands/t3-run.sh"]) == ["tests/test_t3_dispatch.py"]
    # 纯文档不挑测试（守门测试由 with_always_run 另带）；全局夹具 conftest/fakes 与 frontend/src、scripts 必须触发对应测试
    assert affected_tests.select_necessary(REPO, ["docs/vision.md"]) == []
    fixture_picked = affected_tests.select_necessary(REPO, ["tests/fakes.py", "tests/conftest.py"])
    assert "tests/test_auth.py" in fixture_picked and "tests/test_backend_standard.py" in fixture_picked
    assert "tests/test_space_ask_gate.py" in affected_tests.select_necessary(REPO, ["frontend/src/ask.tsx"])
    assert "tests/test_deploy_script.py" in affected_tests.select_necessary(REPO, ["scripts/some_helper.py"])
    assert {"tests/test_ingest_gate.py", "tests/test_self_evolve.py"}.issubset(affected_tests.select_necessary(REPO, ["deploy/ingest-gate.sh"]))
    assert "tests/test_self_evolve.py" in affected_tests.select_necessary(REPO, ["evalbench/helper.py"])
    assert {"tests/test_t3_dispatch.py", "tests/test_self_evolve.py"}.issubset(affected_tests.select_necessary(REPO, ["deploy/hands/self_evolve_lifecycle.py"]))

    # 命令行：默认是必要的那套，--wide 才是连带的那套
    monkeypatch.setattr(affected_tests, "collect_changed_files", lambda *a, **k: quota_fix)
    assert affected_tests.main(["--repo", str(REPO)]) == 0
    default_out = capsys.readouterr().out.split()
    assert default_out == sorted([*affected_tests.ALWAYS_RUN, "tests/test_observatory.py", "tests/test_quotas.py"])
    assert affected_tests.main(["--repo", str(REPO), "--wide"]) == 0
    assert len(capsys.readouterr().out.split()) > len(default_out)



def test_finance_and_ebook_changes_select_their_own_regressions():
    for path in ("hakoniwa/finance.py", "hakoniwa/shop.py"):
        assert "tests/test_books.py" in affected_tests.select_tests_for_paths(REPO, [path])
    for path in ("hakoniwa/books.py", "hakoniwa/books_http.py"):
        selected = affected_tests.select_tests_for_paths(REPO, [path])
        assert "tests/test_ebooks.py" in selected
        assert "tests/test_books.py" not in selected
        assert affected_tests.select_necessary(REPO, [path]) == ["tests/test_ebooks.py"]


def test_mac_align_worker_change_picks_its_regressions():
    changed = ["deploy/mac/music-lyrics-align.py"]
    assert "tests/test_music_lyrics_offset.py" in affected_tests.select_necessary(REPO, changed)
    assert "tests/test_music_lyrics_offset.py" in affected_tests.select_tests_for_paths(REPO, changed)


def test_select_necessary_auto_fallback_and_subdir_and_indirect_db_fixtures(tmp_path):
    """未登记模块自动回退最专一直接/1跳测试、扫描子目录属性测试、多行括号注释 import 不丢、间接 DB fixture 不漏检。"""
    r = tmp_path
    _write(r, "hakoniwa/__init__.py", "")
    _write(r, "hakoniwa/helper_mod.py", "def h():\n    return 1\n")
    _write(r, "hakoniwa/sub_inner.py", "def inner():\n    return 2\n")
    _write(r, "hakoniwa/caller_mod.py", "from .sub_inner import (\n    inner,  # 含右括号注释 (ok)\n)\n")
    _write(r, "tests/test_caller_mod.py", "from hakoniwa import caller_mod\ndef test_c():\n    assert caller_mod\n")
    _write(r, "tests/property/test_prop_helper.py", "from hakoniwa import helper_mod\ndef test_h():\n    assert helper_mod.h() == 1\n")
    _write(
        r,
        "tests/test_indirect_db.py",
        "import pytest\n@example.com\ndef app_client(clean):\n    return clean\ndef test_uses_db(app_client):\n    assert app_client\n",
    )
    _write(
        r,
        "tests/test_usefixtures_db.py",
        "import pytest\n@example.com('pool')\ndef test_mark_db():\n    assert True\n",
    )
    assert affected_tests.select_necessary(r, ["hakoniwa/helper_mod.py"]) == ["tests/property/test_prop_helper.py"]
    assert affected_tests.select_necessary(r, ["hakoniwa/sub_inner.py"]) == ["tests/test_caller_mod.py"]
    assert affected_tests.tests_need_database(r, ["tests/test_indirect_db.py"]) is True
    assert affected_tests.tests_need_database(r, ["tests/test_usefixtures_db.py"]) is True
    # 真实仓库中 http_core 与无同名测试的关键模块不再返回空集
    assert affected_tests.select_necessary(REPO, ["hakoniwa/http_core.py"]) == ["tests/test_api_wrapper.py"]
    assert affected_tests.select_necessary(REPO, ["hakoniwa/workshop_rules.py"]) != []
    assert affected_tests.select_necessary(REPO, ["hakoniwa/music_integrity_cache.py"]) != []


def test_select_necessary_complement_scan_importer_specificity_and_extended_db_detection(tmp_path):
    """回归覆盖（Grok 4.7 Blocking #4 & Non-blocking #6/#7）：
    1) 多个属性测试排在前面时仍扫描全列表补齐业务互补测试（不只看 direct[1]）；
    2) 1 跳上游回退优先依赖数更少的专一模块，而非字典序靠前的大杂烩入口；
    3) autouse DB fixture、间接地 usefixtures、直接 create_pool() 调用均能正确检出需要数据库。
    """
    r = tmp_path
    _write(r, "hakoniwa/__init__.py", "")
    _write(r, "hakoniwa/target_mod.py", "def run():\n    return 1\n")
    _write(r, "hakoniwa/leaf_inner.py", "def v():\n    return 1\n")
    _write(r, "hakoniwa/extra_a.py", "x = 1\n")
    _write(r, "hakoniwa/extra_b.py", "x = 2\n")
    # aaa_hub 字典序靠前但依赖 3 个模块；zzz_specific 字典序靠后但只依赖 leaf_inner
    _write(r, "hakoniwa/aaa_hub.py", "from . import leaf_inner, extra_a, extra_b\n")
    _write(r, "hakoniwa/zzz_specific.py", "from . import leaf_inner\n")
    _write(r, "tests/test_aaa_hub.py", "from hakoniwa import aaa_hub\ndef test_a(): pass\n")
    _write(r, "tests/test_zzz_specific.py", "from hakoniwa import zzz_specific\ndef test_z(): pass\n")
    # 两个更专一的 property 测试排在前面，业务测试排在第 3 位
    _write(r, "tests/property/test_prop_a.py", "from hakoniwa import target_mod\ndef test_p1(): pass\n")
    _write(r, "tests/property/test_prop_b.py", "from hakoniwa import target_mod\ndef test_p2(): pass\n")
    _write(r, "tests/test_target_biz.py", "from hakoniwa import target_mod, extra_a\ndef test_b(): pass\n")

    picked = affected_tests.select_necessary(r, ["hakoniwa/target_mod.py"])
    assert "tests/property/test_prop_a.py" in picked
    assert "tests/test_target_biz.py" in picked
    assert len(picked) == 2

    assert affected_tests.select_necessary(r, ["hakoniwa/leaf_inner.py"]) == ["tests/test_zzz_specific.py"]

    # DB 检测：autouse、间接 usefixtures、直接 create_pool
    _write(
        r,
        "tests/test_autouse_db.py",
        "import pytest\n@example.com(autouse=True)\ndef _seed(clean):\n    return clean\ndef test_ok(): pass\n",
    )
    _write(
        r,
        "tests/test_indirect_usefixtures_db.py",
        "import pytest\n@example.com\ndef db_ready(pool):\n    return pool\n"
        "@pytest.mark.usefixtures('db_ready')\ndef test_ok(): pass\n",
    )
    _write(
        r,
        "tests/test_direct_pool_call.py",
        "from hakoniwa import db\nasync def test_raw():\n    p = await db.create_pool('dsn')\n",
    )
    _write(
        r,
        "tests/test_pure_stub_create_pool.py",
        "async def create_pool(dsn):\n    return None\ndef test_stub():\n    assert True\n",
    )
    assert affected_tests.tests_need_database(r, ["tests/test_autouse_db.py"]) is True
    assert affected_tests.tests_need_database(r, ["tests/test_indirect_usefixtures_db.py"]) is True
    assert affected_tests.tests_need_database(r, ["tests/test_direct_pool_call.py"]) is True
    assert affected_tests.tests_need_database(r, ["tests/test_pure_stub_create_pool.py"]) is False
    # 真实仓库验证：autouse/direct pool 的测试文件不再漏判
    if (REPO / "tests/test_stage2_outing_and_signals.py").is_file():
        assert affected_tests.tests_need_database(REPO, ["tests/test_stage2_outing_and_signals.py"]) is True
    # 核心安全/路由/媒体模块绝不可零覆盖
    for critical in ("hakoniwa/http_core.py", "hakoniwa/privacy_scan.py", "hakoniwa/cinema_extras.py"):
        assert affected_tests.select_necessary(REPO, [critical]), f"核心模块 {critical} 返回空集"


def test_runtime_invariants_mapping_and_db_detection():
    """27 条运行时不变量已纳入日常影响筛选与数据库按需检测，且不误伤无关模块。"""
    bridge_lease_picked = set(affected_tests.select_necessary(REPO, ["hakoniwa/bridge_lease.py"]))
    assert {
        "tests/runtime_invariants/test_f1_identity_and_fifo.py",
        "tests/runtime_invariants/test_f3_lease_and_recovery.py",
        "tests/test_bridge_lease.py",
    } <= bridge_lease_picked

    exit_gate_picked = set(affected_tests.select_necessary(REPO, ["deploy/runtime/exit_gate/__init__.py"]))
    assert {
        "tests/runtime_invariants/test_f4_privilege_and_taint.py",
        "tests/runtime_invariants/test_f5_attribution_and_cards.py",
    } <= exit_gate_picked

    harness_picked = set(affected_tests.select_necessary(REPO, ["tests/runtime_invariants/_pg_runtime.py"]))
    assert set(affected_tests.RUNTIME_INVARIANT_FILES) <= harness_picked

    assert affected_tests.tests_need_database(REPO, ["tests/runtime_invariants/test_f1_identity_and_fifo.py"]) is True
    assert affected_tests.tests_need_database(REPO, ["tests/runtime_invariants/test_f4_privilege_and_taint.py"]) is True

    obs_picked = affected_tests.select_tests_for_paths(REPO, ["hakoniwa/observatory.py"])
    assert not any(p.startswith("tests/runtime_invariants/") for p in obs_picked)
