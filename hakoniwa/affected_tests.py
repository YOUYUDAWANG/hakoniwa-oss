"""按本次改动的路径挑受影响的 pytest 目标文件，避免每次小改动都串行跑全量 80+ 测试套件与重型无头浏览器巡检。

除了下面手写的映射表，还按代码里真实的引用关系挑（2026-11-15 补：全量里悄悄红了 5 个测试，
引入它们的提交一个都没挑中对应测试，因为映射表只登记了一部分）：
- Python：测试文件 import 了被改的模块就挑上；直接用到被改模块的那些模块，它们自己的测试
  （test_<模块名>.py、test_<模块名>_*.py）也挑上。被很多测试共用的基础设施模块不按 import 扩，见 HUB_SHARE。
- 前端：顺着 JS 的 import / 动态 import 和字符串里写的 .css / .js 路径反查，
  哪个 pytest（或它用 node 调起的 tests/*.mjs、*.js 浏览器脚本）引用了受影响的文件就挑上。
- tests/ 下的浏览器脚本和辅助模块：挑调用、import 它们的 pytest。

2026-11-15 需求：「这些测试是不是可以给他们减一下呀 就只要做这种必要的测试 非必要的测试都一概不做」。
当天一次上线要跑二十到七十多个测试文件、四到十三分钟，大半是顺着引用关系连带挑进来的。所以上线门禁现在默认只挑
必要的（select_necessary）：改到的模块自己的测试、这次动过的测试文件、改到的部署脚本自己的测试、守门测试。
上面那套顺着引用关系扩出去的挑法（select_tests_for_paths）留着，要用时加 --wide。
代价：被连带弄坏的旧测试不会在上线时发现；想查就跑 --wide 或 push.sh --full-tests。

用法：
  python -m hakoniwa.affected_tests --repo . --base <rev> [--include-dirty] [--wide]
  python -m hakoniwa.affected_tests --repo . --base <rev> [--include-dirty] --needs-db
  python -m hakoniwa.affected_tests --repo . --base <rev> [--include-dirty] --changed-js
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
from pathlib import Path

SLOW_BROWSER_SUITES = {
    "tests/test_ui_sweep.py",
}

# 不管改了什么都跑的：后端规范的守门测试（docs/backend-standard.md）、开源边界守门测试、
# 以及跨端接口/模块连贯性契约测试（防 404 接口、画风漂移、死设置复活和新表孤岛）。
# 都只读文件、不连库，几秒跑完。
ALWAYS_RUN = (
    "tests/test_backend_standard.py",
    "tests/test_open_source_boundary.py",
    "tests/test_coherence_contracts.py",
)

CHAT_MARKDOWN_PATHS = {
    "frontend/src/ask-markdown.tsx",
    "hakoniwa/static/agent-ui/ask.js",
    "hakoniwa/static/views/chat-core.js",
}
CHAT_MARKDOWN_TEST = "tests/test_chat_markdown_performance.py"

# 直接 import 某个模块的测试文件超过全部测试的这个比例，就当它是基础设施模块（server、seal、auth、nenrin、
# domains、brain.tools 这类），改它时不按 import 关系扩，只用映射表和同名测试——否则改一行就近乎全量。
HUB_SHARE = 0.15
# 直接 import 了超过这个比例的模块的，算汇总入口（server、cli、brain.tools、nijika_mcp、brain.runner），
# 它们自己的测试不当成「用到被改模块的那个模块的测试」
AGGREGATOR_SHARE = 0.2
# 两个比例都至少按这么多个算：仓库很小的时候谈不上基础设施和汇总入口
GRAPH_MIN = 10

# 电子书和财务账本的名字撞了，电子书模块的主测试按这里认。
BACKEND_OWN_TESTS = {"books": "tests/test_ebooks.py"}

BACKEND_MAP: dict[str, tuple[str, ...]] = {
    "chat_scope": ("tests/test_chat_scope.py", "tests/test_space_converse.py"),
    "creation_style": ("tests/test_creation_style.py",),
    "desk_kit": ("tests/test_creation_style.py", "tests/test_desk_kit.py"),
    "agent_ui": ("tests/test_agent_ui.py",),
    "affected_tests": ("tests/test_deploy_script.py",),
    "archive_export": ("tests/test_archive_export.py",),
    "receipt_parse": ("tests/test_receipt_parse.py",),
    "app_insights": ("tests/test_app_insights.py",),
    "attachments": ("tests/test_mailbox.py",),
    "attention": ("tests/test_m1_m2_alter_ego.py",),
    "auth": ("tests/test_auth.py",),
    "relayed_consent": ("tests/test_relayed_consent.py", "tests/test_agent_chat.py", "tests/test_trusted_local_handoff.py", "tests/test_stage1_security_invariants.py"),
    "backfill": ("tests/test_backfill.py",),
    "blobstore": ("tests/test_blobstore.py",),
    "books": ("tests/test_mcp_tool_list.py",),
    "books_http": ("tests/test_ebooks.py", "tests/test_viewer.py"),
    "t3_dispatch": ("tests/test_t3_dispatch.py", "tests/test_workshop_review.py", "tests/test_living_desk_and_observatory.py"),
    "t3_chat_bridge": ("tests/test_t3_delivery_machine.py", "tests/test_t3_workspace.py", "tests/test_oss_round2_counteraudit.py", "tests/test_workshop_kettu.py"),
    "t3_workspace": ("tests/test_t3_workspace.py", "tests/test_workshop_review.py", "tests/test_oss_round2_counteraudit.py", "tests/test_workshop_kettu.py"),
    "workshop_kettu": ("tests/test_workshop_kettu.py", "tests/test_workshop_kettu_integration.py", "tests/test_t3_workspace.py"),
    "workshop_delivery": ("tests/test_workshop_kettu.py", "tests/test_workshop_kettu_integration.py", "tests/test_t3_workspace.py"),
    "workshop_state": ("tests/test_workshop_kettu.py", "tests/test_t3_delivery_machine.py", "tests/test_t3_workspace.py", "tests/test_living_desk_and_observatory.py"),
    "workshop_rules": ("tests/test_workshop_kettu.py", "tests/test_t3_delivery_machine.py", "tests/test_oss_round2_counteraudit.py"),
    "workshop_review": ("tests/test_workshop_review.py", "tests/test_t3_dispatch.py", "tests/test_t3_workspace.py"),
    "domain_hooks": ("tests/test_record_writes.py", "tests/test_domains.py", "tests/test_finance.py", "tests/test_mail.py"),
    "domain_action": ("tests/test_action_pilot_parity.py", "tests/test_record_writes.py", "tests/test_domains.py", "tests/test_offers.py", "tests/test_mcp.py", "tests/test_review_module.py"),
    "goal_step_actions": ("tests/test_action_pilot_parity.py",),
    "person_actions": ("tests/test_action_pilot_parity.py", "tests/test_offers.py", "tests/test_mcp.py", "tests/test_record_writes.py"),
    "bridge_lease": ("tests/test_nijika_bridge.py",),
    "butler": ("tests/test_butler.py",),
    "caldav": ("tests/test_calendar_module.py", "tests/test_ics_recurrence.py"),
    "calendar_hub": ("tests/test_calendar_module.py", "tests/test_ics_recurrence.py"),
    "ics_recurrence": ("tests/test_ics_recurrence.py", "tests/test_calendar_module.py", "tests/test_mail_safety.py"),
    "review_hub": ("tests/test_review_module.py", "tests/test_review_sentences.py", "tests/test_review_auto_analyze.py", "tests/test_voice.py"),
    "review_analysis": ("tests/test_review_module.py", "tests/test_review_sentences.py", "tests/test_review_auto_analyze.py", "tests/test_review_p2_voice_clean.py"),
    "review_actions": ("tests/test_review_module.py", "tests/test_review_auto_analyze.py"),
    "transcript_clean": ("tests/test_transcript_clean.py", "tests/test_review_sentences.py"),
    "cellar": ("tests/test_living_desk_and_observatory.py",),
    "cli": ("tests/test_cli.py",),
    "config": ("tests/test_server.py", "tests/test_backend_integrity.py"),
    "connectors": ("tests/test_server.py",),
    "daylog": ("tests/test_daylog.py",),
    "daytalk": ("tests/test_daytalk.py",),
    "db": ("tests/test_server.py", "tests/test_backend_integrity.py"),
    "domains": ("tests/test_domains.py", "tests/test_finance.py", "tests/test_m1_m2_alter_ego.py", "tests/test_shop.py"),
    "events": ("tests/test_events_notify_wake.py", "tests/test_flow.py", "tests/test_m1_m2_alter_ego.py", "tests/test_nijika_bridge.py", "tests/test_jimoty_reminders.py"),
    "event_coalescer": ("tests/test_shield_record.py", "tests/test_living_desk_and_observatory.py", "tests/test_event_wake.py", "tests/test_jimoty_reminders.py"),
    "jimoty": ("tests/test_jimoty_reminders.py",),
    "fanear": ("tests/test_fanear.py",),
    "fanear_dav": ("tests/test_fanear_dav.py",),
    "finance": ("tests/test_books.py", "tests/test_shop.py", "tests/test_finance.py", "tests/test_m1_m2_alter_ego.py"),
    "follow": ("tests/test_flow_photos_github.py",),
    "gdrive": ("tests/test_gdrive.py", "tests/test_mail.py", "tests/test_voice.py", "tests/test_voice_upload_and_parallel.py"),
    "gdrive_ops": ("tests/test_gdrive.py", "tests/test_mcp_tool_list.py", "tests/test_access_gates.py"),
    "voice": ("tests/test_voice.py", "tests/test_voice_upload_and_parallel.py", "tests/test_review_sentences.py"),
    "gcal": ("tests/test_gcal.py", "tests/test_schedule_write.py", "tests/test_calendar_module.py", "tests/test_ics_recurrence.py"),
    "desk_pack": ("tests/test_desk_pack.py", "tests/test_schedule_write.py"),
    "github_hook": ("tests/test_flow_photos_github.py",),
    "goal_sync": ("tests/test_domains.py",),
    "hands": ("tests/test_hands.py", "tests/test_nijika_bridge.py"),
    "heart": ("tests/test_heart.py",),
    "sense_distill": ("tests/test_mind_kernel.py", "tests/test_sense_sync.py", "tests/test_life_recall.py", "tests/test_wechat_archive.py", "tests/test_weekly_brief_recall.py"),
    "sense_sync": ("tests/test_sense_sync.py", "tests/test_mind_kernel.py"),
    "life_recall": ("tests/test_life_recall.py", "tests/test_mind_kernel.py"),
    "wechat_archive": ("tests/test_wechat_archive.py", "tests/test_life_recall.py"),
    "cognition_retrieval": (
        "tests/test_cognition_retrieval.py",
        "tests/test_context_builder.py",
        "tests/test_persona_cards.py",
        "tests/test_life_recall.py",
    ),
    "context_builder": (
        "tests/test_context_builder.py",
        "tests/test_cognition_retrieval.py",
        "tests/test_pi_context_oci.py",
        "tests/test_nijika_bridge.py",
        "tests/test_chat_scope.py",
        "tests/test_mind_kernel.py",
    ),
    "insight": ("tests/test_insight.py",),
    "inventory": ("tests/test_inventory.py",),
    "live": ("tests/test_live.py",),
    "living_desk": ("tests/test_living_desk_and_observatory.py",),
    "loop": ("tests/test_loop.py",),
    "machine_metrics": ("tests/test_observatory.py", "tests/test_living_desk_and_observatory.py"),
    "mail": ("tests/test_mail.py", "tests/test_mail_m4.py", "tests/test_mail_safety.py", "tests/test_m1_m2_alter_ego.py"),
    "mail_safety": ("tests/test_mail_safety.py", "tests/test_mail.py", "tests/test_mail_threads.py", "tests/test_mailbox.py"),
    "mail_triage": ("tests/test_mail_m4.py", "tests/test_mail.py", "tests/test_mail_threads.py"),
    "mail_drivers": ("tests/test_mail_drivers.py", "tests/test_mail_m4.py", "tests/test_mailbox.py", "tests/test_mailbox_imap.py"),
    "mail_search": ("tests/test_mail_search.py", "tests/test_mailbox.py"),
    "mail_threads": ("tests/test_mail_threads.py", "tests/test_mail_m4.py", "tests/test_mailbox.py"),
    "mail_http": ("tests/test_mail.py", "tests/test_mailbox.py", "tests/test_mail_drivers.py", "tests/test_mail_search.py", "tests/test_mail_threads.py", "tests/test_mail_m4.py", "tests/test_finance.py"),
    "connectors_http": ("tests/test_backfill.py", "tests/test_voice_upload_and_parallel.py", "tests/test_flow.py"),
    "mailbox": ("tests/test_mailbox.py", "tests/test_mailbox_imap.py", "tests/test_mail_drivers.py", "tests/test_mail_search.py", "tests/test_mail_threads.py"),
    "making_clean": ("tests/test_b3_info.py",),
    "mcp_tools": ("tests/test_mcp.py", "tests/test_nijika_bridge.py", "tests/test_nijika_cinema_media.py", "tests/test_nijika_music_ingest.py"),
    "cinema": ("tests/test_cinema.py",),
    "cinema_media": ("tests/test_nijika_cinema_media.py", "tests/test_cinema.py", "tests/test_media_routines.py"),
    "cinema_ops": ("tests/test_nijika_cinema_media.py",),
    "media_routines": ("tests/test_media_routines.py", "tests/test_routines.py"),
    "routines": ("tests/test_routines.py", "tests/test_media_routines.py"),
    "music": ("tests/test_music.py",),
    "music_http": ("tests/test_music.py", "tests/test_music_bring.py", "tests/test_music_control.py", "tests/test_offers.py"),
    "music_bring": ("tests/test_music_bring.py", "tests/test_nijika_music_ingest.py"),
    "music_control": ("tests/test_music_control.py", "tests/test_nijika_music_pick.py"),
    "space_control": ("tests/test_space_control.py",),
    "music_feedback": ("tests/test_music_feedback.py", "tests/test_music_online.py"),
    "music_foryou": ("tests/test_music_foryou.py",),
    "music_history": ("tests/test_music_history.py",),
    "music_lore": ("tests/test_music_lore.py",),
    "music_media": ("tests/test_music.py", "tests/test_music_lyrics_check.py"),
    "music_lyrics_match": ("tests/test_music.py", "tests/test_music_lyrics_check.py"),
    "music_lyrics_timeline": ("tests/test_music.py", "tests/test_music_lyrics_check.py"),
    "music_online": ("tests/test_music_online.py",),
    "music_picks": ("tests/test_music_picks.py", "tests/test_music_recs.py", "tests/test_music_foryou.py"),
    "music_recs": ("tests/test_music_recs.py", "tests/test_music_picks.py"),
    "music_say": ("tests/test_music_say.py",),
    "music_song_art": ("tests/test_music_song_art.py",),
    "music_talk": ("tests/test_music_talk.py",),
    "nenrin": ("tests/test_views.py", "tests/test_portrait.py"),
    "nexts": ("tests/test_b3_info.py",),
    "chat_title": ("tests/test_chat_title.py",),
    "nijika_bridge": ("tests/test_nijika_bridge.py", "tests/test_chat_title.py"),
    "nijika_mcp": ("tests/test_nijika_bridge.py", "tests/test_t3_dispatch.py", "tests/test_mcp.py", "tests/test_nijika_music_pick.py", "tests/test_nijika_cinema_media.py", "tests/test_nijika_music_ingest.py", "tests/test_space_control.py"),
    "notify": ("tests/test_flow.py",),
    "observatory": ("tests/test_living_desk_and_observatory.py", "tests/test_shop.py", "tests/test_observatory.py", "tests/test_desk_pack.py", "tests/test_fx.py"),
    "fx": ("tests/test_fx.py", "tests/test_observatory.py", "tests/test_ops_health.py"),
    "ops_health": ("tests/test_ops_health.py", "tests/test_fx.py"),
    "phone_apps": ("tests/test_observatory.py", "tests/test_desk_pack.py", "tests/test_phone_live.py"),
    "phone_live": ("tests/test_phone_live.py", "tests/test_observatory.py", "tests/test_desk_pack.py"),
    "offers": ("tests/test_offers.py",),
    "overview": ("tests/test_m0_alter_ego.py",),
    "passkeys": ("tests/test_passkeys.py",),
    "persona_cards": ("tests/test_persona_cards.py", "tests/test_persona_runtime_v03.py"),
    "persona_runtime": ("tests/test_persona_runtime_v03.py", "tests/test_persona_cards.py", "tests/test_persona_native_history_claim.py"),
    "photos": ("tests/test_flow_photos_github.py",),
    "pm": ("tests/test_pm.py", "tests/test_paused_projects.py"),
    "portrait": ("tests/test_portrait.py",),
    "presence": ("tests/test_living_desk_and_observatory.py", "tests/test_observatory.py"),
    "probe": ("tests/test_hands.py",),
    "pulse": ("tests/test_pulse.py", "tests/test_living_desk_and_observatory.py"),
    "qqtalk": ("tests/test_qqtalk.py",),
    "together": ("tests/test_together.py", "tests/test_mcp.py"),
    "quotas": ("tests/test_quotas.py", "tests/test_quota_unified.py"),
    "quota_unified": ("tests/test_quota_unified.py",),
    "say": ("tests/test_say_cards.py", "tests/test_say_whisper.py"),
    "sanctuary": ("tests/test_creation_style.py", "tests/test_desk_kit.py", "tests/test_sanctuary_and_workshop_live.py", "tests/test_mcp.py"),
    "seal": ("tests/test_auth.py",),
    "shop": ("tests/test_books.py", "tests/test_shop.py", "tests/test_finance.py", "tests/test_living_desk_and_observatory.py"),
    "http_core": ("tests/test_api_wrapper.py", "tests/test_server.py"),
    "server": ("tests/test_server.py", "tests/test_backend_integrity.py"),
    "records_http": ("tests/test_record_writes.py", "tests/test_domains.py", "tests/test_upgrades.py", "tests/test_flow.py"),
    "card_actions": ("tests/test_butler.py", "tests/test_schedule_write.py", "tests/test_nijika_bridge.py"),
    "chat_bridge_runtime": ("tests/test_butler.py", "tests/test_nijika_bridge.py", "tests/test_plain_chat.py", "tests/test_chat_title.py"),
    "confirm_cards": ("tests/test_butler.py", "tests/test_schedule_write.py", "tests/test_nijika_bridge.py"),
    "butler_http": ("tests/test_butler.py", "tests/test_nijika_bridge.py", "tests/test_heart.py", "tests/test_portrait.py"),
    "streams": ("tests/test_streams_resync.py", "tests/test_agent_ui.py", "tests/test_record_writes.py"),
    "trajectory": ("tests/test_experience.py",),
    "views": ("tests/test_views.py",),
    "words": ("tests/test_words.py", "tests/test_t3_dispatch.py", "tests/test_desk_marks.py", "tests/test_desk_pack.py"),
}

BRAIN_MAP: dict[str, tuple[str, ...]] = {
    "plain": ("tests/test_output_safety.py",),
    "llm": ("tests/test_butler.py", "tests/test_model_calls.py", "tests/test_exp_c_routing_ledger_sentinel.py", "tests/test_pi_context_oci.py"),
    "schedule": ("tests/test_loop.py", "tests/test_nijika_bridge.py", "tests/test_schedule_retry.py"),
    "stream": ("tests/test_nijika_bridge.py",),
}

RUNTIME_INVARIANT_FILES = (
    "tests/runtime_invariants/test_f1_identity_and_fifo.py",
    "tests/runtime_invariants/test_f2_cancel_and_withdrawal.py",
    "tests/runtime_invariants/test_f3_lease_and_recovery.py",
    "tests/runtime_invariants/test_f4_privilege_and_taint.py",
    "tests/runtime_invariants/test_f5_attribution_and_cards.py",
    "tests/runtime_invariants/test_f6_goal_monotonicity.py",
    "tests/runtime_invariants/test_f7_delivery_idempotency.py",
)

RUNTIME_INVARIANT_MAP: dict[str, tuple[str, ...]] = {
    "hakoniwa/bridge_lease.py": (
        "tests/runtime_invariants/test_f1_identity_and_fifo.py",
        "tests/runtime_invariants/test_f3_lease_and_recovery.py",
    ),
    "hakoniwa/nijika_bridge.py": (
        "tests/runtime_invariants/test_f1_identity_and_fifo.py",
        "tests/runtime_invariants/test_f2_cancel_and_withdrawal.py",
        "tests/runtime_invariants/test_f3_lease_and_recovery.py",
        "tests/runtime_invariants/test_f4_privilege_and_taint.py",
        "tests/runtime_invariants/test_f5_attribution_and_cards.py",
        "tests/runtime_invariants/test_f7_delivery_idempotency.py",
    ),
    "hakoniwa/bg_control.py": (
        "tests/runtime_invariants/test_f2_cancel_and_withdrawal.py",
        "tests/runtime_invariants/test_f3_lease_and_recovery.py",
    ),
    "hakoniwa/chat_interact.py": (
        "tests/runtime_invariants/test_f5_attribution_and_cards.py",
    ),
    "hakoniwa/chat_bridge_runtime.py": (
        "tests/runtime_invariants/test_f2_cancel_and_withdrawal.py",
        "tests/runtime_invariants/test_f7_delivery_idempotency.py",
    ),
    "hakoniwa/intent_loop.py": (
        "tests/runtime_invariants/test_f6_goal_monotonicity.py",
    ),
    "hakoniwa/nijika_artifacts.py": (
        "tests/runtime_invariants/test_f4_privilege_and_taint.py",
    ),
    "deploy/runtime/exit_gate/__init__.py": (
        "tests/runtime_invariants/test_f4_privilege_and_taint.py",
        "tests/runtime_invariants/test_f5_attribution_and_cards.py",
    ),
    "deploy/runtime/nijika_turn_blocks.py": (
        "tests/runtime_invariants/test_f4_privilege_and_taint.py",
        "tests/runtime_invariants/test_f5_attribution_and_cards.py",
    ),
    "deploy/runtime/nijika_hermes_daemon.py": (
        "tests/runtime_invariants/test_f2_cancel_and_withdrawal.py",
    ),
    "deploy/runtime/nijika_bridge_client.py": (
        "tests/runtime_invariants/test_f3_lease_and_recovery.py",
        "tests/runtime_invariants/test_f7_delivery_idempotency.py",
    ),
}

DB_FIXTURE_RE = re.compile(r"\bdef\s+test_\w*\s*\([^)]*\b(?:pool|clean|fresh_schema|pg_runtime|rt_clean)\b", re.S)

STATIC_DIR = "hakoniwa/static"
STATIC_EXTS = (".js", ".mjs", ".css", ".html")
SCRIPT_EXTS = (".mjs", ".js")
# 前端文件里引用别的前端文件：import 'x.js'、import('x.js')、'/static/space/space.css' 这类字符串，CSS 的 @import url(x.css)
_QUOTED_REF_RE = re.compile(r"""['"`]([^'"`\s]+?\.(?:m?js|css|html))(?:[?#][^'"`\s]*)?['"`]""")
_CSS_URL_RE = re.compile(r"""url\(\s*['"]?([^'")\s]+?\.css)""")
# 测试和浏览器脚本里写的前端路径：'/static/space/space-shell.js'、path.join(STATIC, ...) 拼出来的就只能靠文件名
_STATIC_PATH_RE = re.compile(r"""static/([\w./-]+?\.(?:m?js|css|html))""")
# pytest 里真去读、去跑的写法：SPACE / "x.css"、Path("…/x.js")、HERE.with_name("x.mjs")、"/static/…" 网址。
# 列表、参数里的文件名多半是假数据（如 test_devloop 的 files_changed=["hakoniwa/static/app.js"]），不算
_PY_FILE_REF_RE = re.compile(
    r"""(?:(/)\s*|\b(Path|open|with_name|joinpath)\(\s*)?(['"])([^'"\s]+?\.(?:m?js|css|html))\3"""
)
# 只认真去点这个模块的写法：monkeypatch.setattr("hakoniwa.x"…)、patch(…)、import_module(…)、resources.files(…)。
# 引号里顺嘴出现的名字不算。test_devloop 用 assert "hakoniwa.affected_tests" not in chunk 检查日志文本，
# 不是在用这个模块；算成引用的话，一改挑选映射就会把要数据库的 test_devloop 选进来。
_DOTTED_MOD_RE = re.compile(
    r"""\b(?:setattr|patch|import_module|__import__|files)\(\s*['"](hakoniwa(?:\.\w+)+)"""
)
_IMPORT_STMT_RE = re.compile(
    r"^[ \t]*(from[ \t]+\.*[\w.]*[ \t]+import[ \t]+(?:\([^)]*\)|[^\n]*)|import[ \t]+[^\n]*)", re.M
)


def _module_name(rel: str) -> str:
    parts = list(Path(rel).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _walk_files(repo: Path, top: str, suffixes: tuple[str, ...]) -> list[str]:
    """top 下面这些后缀的文件（相对仓库的路径）。不跟目录软链、读不了的目录跳过：
    线上 hakoniwa/static/nijika 是指向 /mnt/s10 网盘挂载的软链，挂载断了会报 Input/output error（2026-11-15 实测）。"""
    # 不用 os.walk：它判断子目录时会跟着软链去 stat，断掉的网盘挂载要等两秒多才报错
    out: list[str] = []
    todo = [repo / top]
    while todo:
        d = todo.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    if e.name not in ("node_modules", "__pycache__"):
                        todo.append(Path(e.path))
                elif e.name.endswith(suffixes):
                    out.append(Path(e.path).relative_to(repo).as_posix())
            except OSError:
                continue
    return sorted(out)


class _RepoIndex:
    """一次挑选里用到的引用关系：Python 的 import 图、前端文件之间的引用图、测试引用了哪些前端文件和浏览器脚本。"""

    def __init__(self, repo: Path):
        self.repo = repo
        self._src: dict[str, str] = {}
        tests_dir = repo / "tests"
        self.tests = sorted(
            p.relative_to(repo).as_posix()
            for p in (tests_dir.rglob("test_*.py") if tests_dir.is_dir() else ())
            if "__pycache__" not in p.parts
        )
        self.scripts = sorted(
            f"tests/{f.name}" for f in tests_dir.glob("*") if f.suffix in SCRIPT_EXTS
        ) if tests_dir.is_dir() else []
        self._py_built = False
        self._static_built = False

    def src(self, rel: str) -> str:
        if rel not in self._src:
            try:
                self._src[rel] = (self.repo / rel).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                self._src[rel] = ""
        return self._src[rel]

    # ---------- Python ----------

    def _build_py(self) -> None:
        if self._py_built:
            return
        self._py_built = True
        self.mods: dict[str, str] = {}
        for rel in _walk_files(self.repo, "hakoniwa", (".py",)):
            self.mods[_module_name(rel)] = rel
        self.importers: dict[str, set[str]] = {}
        self.imports_of: dict[str, set[str]] = {}
        for mod, rel in self.mods.items():
            deps = {d for d in self._py_imports(rel) if d in self.mods and d != mod and not d.startswith(f"{mod}.")}
            self.imports_of[mod] = deps
            for dep in deps:
                self.importers.setdefault(dep, set()).add(mod)
        helpers = {
            f.stem: f"tests/{f.name}"
            for f in (self.repo / "tests").glob("*.py")
            if f.name != "conftest.py"
        } if (self.repo / "tests").is_dir() else {}
        self.test_imports = {t: self._py_imports(t, helpers) for t in self.tests}

    def _py_imports(self, rel: str, helpers: dict[str, str] | None = None) -> set[str]:
        """rel 这个文件 import 了哪些 hakoniwa 模块（点分名）；测试文件还算上它 import 的 tests/ 辅助模块（相对路径）。"""
        src = self.src(rel)
        # 整个文件 ast.parse 太慢（大测试文件几千行），先用正则摘出 import 语句（含函数里的延迟 import），再逐条解析；
        # 若遇到多行 import 括号内含 ')' 注释导致正则截断报 SyntaxError，则对该文件回退完整 ast.parse 绝不静默丢弃。
        nodes: list[ast.stmt] = []
        need_full_ast = False
        for stmt in _IMPORT_STMT_RE.findall(src):
            try:
                nodes.extend(ast.parse(stmt.strip()).body)
            except (SyntaxError, ValueError):
                need_full_ast = True
                break
        if need_full_ast:
            nodes = []
            try:
                tree = ast.parse(src)
                nodes = [n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))]
            except SyntaxError:
                nodes = []
        pkg = list(Path(rel).parent.parts)
        out: set[str] = set()
        for node in nodes:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    out.add(alias.name)
                    if helpers and alias.name in helpers:
                        out.add(helpers[alias.name])
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = pkg[: len(pkg) - (node.level - 1)] if node.level > 1 else pkg
                    name = ".".join(base + ([node.module] if node.module else []))
                else:
                    name = node.module or ""
                    if helpers and name in helpers:
                        out.add(helpers[name])
                        continue
                out.add(name)
                for alias in node.names:
                    out.add(f"{name}.{alias.name}")
        if helpers is not None:
            # 测试里用字符串点名的模块：monkeypatch.setattr("hakoniwa.gcal.fetch", ...)、import_module("hakoniwa.x")。
            # 断言、锁名、域名里的同形文本不算（见 _DOTTED_MOD_RE）。
            for dotted in _DOTTED_MOD_RE.findall(src):
                parts = dotted.split(".")
                while len(parts) > 1 and ".".join(parts) not in self.mods:
                    parts.pop()
                out.add(".".join(parts))
        return {x for x in out if x.startswith("hakoniwa") or x.startswith("tests/")}

    def tests_importing(self, target: str) -> set[str]:
        self._build_py()
        return {t for t, deps in self.test_imports.items() if target in deps}

    def is_hub(self, mod: str) -> bool:
        return len(self.tests_importing(mod)) > max(GRAPH_MIN, HUB_SHARE * len(self.tests))

    def python_tests(self, rel: str) -> set[str]:
        """改了 hakoniwa/ 下的 rel：import 它的测试，加上直接用到它的模块各自的测试。基础设施模块和包的 __init__ 不扩。"""
        self._build_py()
        mod = _module_name(rel)
        if rel.endswith("__init__.py") or self.is_hub(mod):
            return set()
        picked = self.tests_importing(mod)
        for user in self.importers.get(mod, ()):
            # server、cli、brain.tools、nijika_mcp 这类入口把大半模块都 import 了，它们自己的测试不专门测 mod
            if len(self.imports_of.get(user, ())) > max(GRAPH_MIN, AGGREGATOR_SHARE * len(self.mods)):
                continue
            stem = user.rsplit(".", 1)[-1]
            for t in self.tests_importing(user):
                name = Path(t).stem
                if name == f"test_{stem}" or name.startswith(f"test_{stem}_"):
                    picked.add(t)
        return picked

    # ---------- 前端 ----------

    def _build_static(self) -> None:
        if self._static_built:
            return
        self._static_built = True
        self.static: set[str] = set(_walk_files(self.repo, STATIC_DIR, STATIC_EXTS))
        self.static_by_name: dict[str, list[str]] = {}
        for rel in sorted(self.static):
            self.static_by_name.setdefault(Path(rel).name, []).append(rel)
        # 谁引用了谁 → 反过来：改了 X，引用 X 的文件（一路往上）都受影响
        self.static_users: dict[str, set[str]] = {}
        for rel in self.static:
            for dep in self._static_refs_of_static(rel):
                if dep != rel:
                    self.static_users.setdefault(dep, set()).add(rel)
        # 测试一侧：每个 pytest 引用了哪些前端文件、调起了哪些浏览器脚本（脚本再引用脚本的也算）
        script_names = {Path(s).name: s for s in self.scripts}
        self.script_deps: dict[str, set[str]] = {}
        for s in self.scripts:
            text = self.src(s)
            self.script_deps[s] = {
                other for name, other in script_names.items()
                if other != s and self._mentions(text, name)
            }
        # pytest 自己提到的前端文件多半是读文本做断言，只依赖那一个文件；
        # 用 node 跑起来的浏览器脚本才会把入口文件 import 进来的整条链都执行一遍
        self.test_scripts: dict[str, set[str]] = {}
        self.test_static_read: dict[str, set[str]] = {}
        self.test_static_run: dict[str, set[str]] = {}
        script_refs: dict[str, set[str]] = {}
        for t in self.tests:
            text = self.src(t)
            refs = self._py_file_refs(text)
            reach = {s for s in self.scripts if s in refs}
            todo = list(reach)
            while todo:
                for nxt in self.script_deps.get(todo.pop(), ()):
                    if nxt not in reach:
                        reach.add(nxt)
                        todo.append(nxt)
            self.test_scripts[t] = reach
            self.test_static_read[t] = refs & self.static
            run: set[str] = set()
            for s in reach:
                if s not in script_refs:
                    script_refs[s] = self._static_refs_in_test_text(self.src(s))
                run |= script_refs[s]
            self.test_static_run[t] = run

    @staticmethod
    def _mentions(text: str, filename: str) -> bool:
        if filename not in text:
            return False
        return re.search(rf"(?<![\w.-]){re.escape(filename)}(?![\w-])", text) is not None

    def _resolve_static(self, spec: str, from_dir: str) -> str | None:
        spec = spec.split("?", 1)[0].split("#", 1)[0]
        if spec.startswith(("http:", "https:", "//", "data:")):
            return None
        if spec.startswith("/static/"):
            cand = "hakoniwa" + spec
        elif spec.startswith("/"):
            cand = STATIC_DIR + spec
        else:
            cand = os.path.normpath(os.path.join(from_dir, spec)).replace("\\", "/")
        return cand if cand in self.static else None

    def _static_refs_of_static(self, rel: str) -> set[str]:
        text = self.src(rel)
        from_dir = str(Path(rel).parent)
        out: set[str] = set()
        for spec in _QUOTED_REF_RE.findall(text) + _CSS_URL_RE.findall(text):
            hit = self._resolve_static(spec, from_dir)
            if hit:
                out.add(hit)
        return out

    def _py_file_refs(self, text: str) -> set[str]:
        """pytest 里真去读、去跑的前端文件和浏览器脚本（相对仓库的路径）。"""
        scripts_by_name = {Path(s).name: s for s in self.scripts}
        out: set[str] = set()
        for slash, call, _quote, spec in _PY_FILE_REF_RE.findall(text):
            if not (slash or call or spec.startswith("/static/")):
                continue
            name = Path(spec).name
            if name in scripts_by_name:
                out.add(scripts_by_name[name])
            if "static/" in spec:
                cand = f"{STATIC_DIR}/{spec.rsplit('static/', 1)[1]}"
                if cand in self.static:
                    out.add(cand)
                    continue
            cands = self.static_by_name.get(name, [])
            if "/" in spec:   # "views/chat.js" 这样带了上级目录的，按后缀认
                narrowed = [c for c in cands if c.endswith("/" + spec.lstrip("./"))]
                cands = narrowed or cands
            out.update(cands)
        return out

    def _static_refs_in_test_text(self, text: str) -> set[str]:
        out: set[str] = set()
        for tail in _STATIC_PATH_RE.findall(text):
            cand = f"{STATIC_DIR}/{tail}"
            if cand in self.static:
                out.add(cand)
        # path.join(STATIC, 'space', 'x.js')、SPACE / "x.css" 这类拼出来的路径只剩文件名；同名文件（如两个 chat.js）都算上
        for name, rels in self.static_by_name.items():
            if self._mentions(text, name):
                out.update(rels)
        return out

    def static_tests(self, rel: str) -> set[str]:
        """改了前端文件 rel：引用它、或引用了（一路）引用它的入口文件的 pytest。"""
        self._build_static()
        affected = {rel}
        todo = [rel]
        while todo:
            for user in self.static_users.get(todo.pop(), ()):
                if user not in affected:
                    affected.add(user)
                    todo.append(user)
        name = Path(rel).name
        picked = {t for t, refs in self.test_static_read.items() if rel in refs}
        picked |= {t for t, refs in self.test_static_run.items() if refs & affected}
        if rel not in self.static:   # 删掉的文件：图里已经没有它，按文件名找还提着它的测试
            picked |= {
                t for t in self.tests
                if self._mentions(self.src(t), name)
                or any(self._mentions(self.src(s), name) for s in self.test_scripts.get(t, ()))
            }
        return {t for t in picked if t not in SLOW_BROWSER_SUITES}

    def script_tests(self, rel: str) -> set[str]:
        """改了 tests/ 下的浏览器脚本 rel：用 node 调起它（或调起引用它的脚本）的 pytest。"""
        self._build_static()
        picked = {t for t, reach in self.test_scripts.items() if rel in reach}
        if rel not in self.scripts:
            name = Path(rel).name
            picked |= {t for t in self.tests if self._mentions(self.src(t), name)}
        return {t for t in picked if t not in SLOW_BROWSER_SUITES}


def _git_lines(repo: Path, *args: str) -> list[str]:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if proc.returncode != 0:
        return []
    return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]


def collect_changed_files(repo: Path, base: str | None = None, *, include_dirty: bool = False) -> list[str]:
    head = _git_lines(repo, "rev-parse", "HEAD")
    head_sha = head[0] if head else ""
    base_sha = ""
    if base:
        resolved = _git_lines(repo, "rev-parse", "--verify", f"{base}^{{commit}}")
        if resolved:
            base_sha = resolved[0]

    changed: set[str] = set()
    if base_sha and head_sha and base_sha != head_sha:
        changed.update(_git_lines(repo, "diff", "--name-only", f"{base_sha}..{head_sha}"))

    if include_dirty:
        changed.update(_git_lines(repo, "diff", "--name-only", "HEAD"))
        changed.update(_git_lines(repo, "diff", "--name-only", "--cached"))
        changed.update(_git_lines(repo, "ls-files", "--others", "--exclude-standard"))

    if not changed and head_sha:
        changed.update(_git_lines(repo, "diff", "--name-only", "HEAD~1..HEAD"))

    return sorted(changed)


def select_tests_for_paths(repo: Path, changed_paths: list[str]) -> list[str]:
    picked: set[str] = set()
    index = _RepoIndex(repo)

    for raw in changed_paths:
        p = raw.replace("\\", "/").lstrip("./")
        if not p:
            continue
        if inv_tests := RUNTIME_INVARIANT_MAP.get(p):
            picked.update(inv_tests)
        if p in CHAT_MARKDOWN_PATHS:
            picked.add(CHAT_MARKDOWN_TEST)

        # 1. 直接改动的测试文件或浏览器巡检脚本
        if p.startswith("tests/"):
            if p in ("tests/runtime_invariants/_pg_runtime.py", "tests/runtime_invariants/conftest.py"):
                picked.update(RUNTIME_INVARIANT_FILES)
                continue
            if p.endswith(SCRIPT_EXTS):   # 浏览器脚本：挑用 node 调起它的 pytest
                picked.update(index.script_tests(p))
            elif p.endswith(".py") and not Path(p).name.startswith("test_") and Path(p).name != "conftest.py":
                picked.update(index.tests_importing(p))   # fakes.py、browser_env.py 这类辅助模块：挑 import 它的测试
            if p.endswith(".py") and Path(p).name.startswith("test_"):
                picked.add(p)
            elif Path(p).name in ("ui_sweep.mjs", "contrast_sweep.mjs"):
                picked.add("tests/test_ui_sweep.py")
            elif Path(p).name == "space_converse_check.mjs":
                picked.add("tests/test_space_converse.py")
            elif Path(p).name == "space_review_behavior.mjs":
                picked.add("tests/test_review_module.py")
            elif Path(p).name == "space_nav_order_behavior.mjs":
                picked.add("tests/test_space_shell.py")
            elif "music" in Path(p).name:
                picked.add("tests/test_space_music_ui.py")
                if "music_online" in Path(p).name:
                    picked.add("tests/test_music_online.py")
            continue

        # 2. 部署脚本与工具脚本
        if p.startswith("scripts/"):
            own = f"tests/test_{Path(p).stem.replace('-', '_')}.py"
            picked.add(own if (repo / own).is_file() else "tests/test_deploy_script.py")
            continue
        if p.startswith("deploy/"):
            picked.add("tests/test_deploy_script.py")
            if p == "deploy/sync-global-agents.py":
                picked.add("tests/test_user_standards_sync.py")
            if p.startswith("deploy/hands/"):
                picked.add("tests/test_t3_dispatch.py")
                own = f"tests/test_{Path(p).stem.replace('-', '_')}.py"
                if (repo / own).is_file():
                    picked.add(own)
            if p.startswith("deploy/mac/") and "collector" in Path(p).name:   # Mac 上的采集器：电脑活动、手机屏幕使用
                picked.update(("tests/test_collector_aw.py", "tests/test_collector_screentime.py"))
            if p == "deploy/mac/music-lyrics-align.py":
                picked.add("tests/test_music_lyrics_offset.py")
            if p.startswith(("deploy/runtime/", "deploy/wsl/")):   # 跨平台共享运行时（Studio/WSL）常驻守护与双车道流式桥
                picked.update((
                    "tests/test_nijika_bridge.py",
                    "tests/test_pi_context_invariants.py",
                    "tests/test_daemon_compaction.py",
                    "tests/test_persona_shared_revocation.py",
                    "tests/test_exit_gate.py",
                    "tests/test_browser_isolation_invariants.py",
                    "tests/test_wave3_prefix_cache_and_compaction.py",
                ))
            continue

        # 3. 数据库迁移
        if p.startswith("hakoniwa/migrations/"):
            picked.update(("tests/test_backend_integrity.py", "tests/test_server.py"))
            continue

        # 4. 前端静态资源（只挑对应的轻量静态/路由契约测试，不拉起全站无头浏览器巡检）
        if p.startswith("hakoniwa/static/"):
            name = Path(p).name
            if p.endswith(".js"):
                picked.add("tests/test_js_syntax.py")
            if name == "words.js":   # 页面用的叫法表（从 hakoniwa/words.py 生成）
                picked.add("tests/test_words.py")
            if p.endswith(".css"):
                picked.update(("tests/test_design_budget.py", "tests/test_adversarial_m1_css.py"))
            if (name.startswith("os") or name == "app.js") and p.endswith((".js", ".css")):
                picked.update(("tests/test_os_frontend.py", "tests/test_os_apple.py"))
            if name in ("finance.js", "os-app-domains.js", "forms.js"):
                picked.update(("tests/test_finance.py", "tests/test_m1_m2_alter_ego.py"))
            if name in ("finance.js", "os-app-domains.js", "shop-summary.js", "observatory-view.js"):
                picked.add("tests/test_shop.py")
            if name in ("mail.js", "os-app-mail.js"):
                picked.update(("tests/test_mail.py", "tests/test_m1_m2_alter_ego.py"))
            if name == "mailbox.js":
                picked.add("tests/test_mailbox.py")
            if "music" in name:
                picked.add("tests/test_space_music_ui.py")
            if name.startswith("music-online"):
                picked.add("tests/test_music_online.py")
            if name.startswith("say-"):
                picked.update(("tests/test_say_cards.py", "tests/test_say_whisper.py"))
            if name == "nijika-offer.js":
                picked.add("tests/test_offers.py")
            if name in ("projects.js", "os-app-projects.js"):
                picked.update(("tests/test_pm.py", "tests/test_paused_projects.py"))
            if name == "passkey.js":
                picked.add("tests/test_passkeys.py")
            if p.startswith("hakoniwa/static/space/") and name in ("omni-converse.js", "converse-core.js", "ask-view.js", "space-talk.css"):
                picked.add("tests/test_space_converse.py")
            if p.startswith("hakoniwa/static/space/"):   # 新空间的页面：至少跑它自己的那份静态检查
                picked.add("tests/test_space_shell.py")
                picked.add("tests/test_space_motion.py")
                if "review" in name:
                    picked.add("tests/test_review_module.py")
                if "calendar" in name:
                    picked.add("tests/test_calendar_module.py")
            if p in ("hakoniwa/static/ui/tokens.css",) or p.startswith("frontend/src/"):
                picked.add("tests/test_space_motion.py")
            # 外壳管着顶部入口和数字键：改它会牵动整页对话的入口，和听歌巡检里靠数字键切界面的那些步骤
            # （2026-11-13 拆导航时这两份没被挑出来，是手动跑才发现它们坏了）
            if p == "hakoniwa/static/space/space-shell.js":
                picked.update(("tests/test_space_converse.py", "tests/test_space_music_ui.py"))
            # 顺着前端引用关系：引用了它、或引用了（一路）引用它的入口文件的测试和浏览器脚本
            picked.update(index.static_tests(p))
            continue

        # 5. Python 后端模块
        if p.startswith("hakoniwa/") and p.endswith(".py"):
            stem = Path(p).stem
            # 顺着 import 关系：import 它的测试、直接用到它的模块各自的测试（基础设施模块除外）
            picked.update(t for t in index.python_tests(p) if t not in SLOW_BROWSER_SUITES)
            if p.startswith("hakoniwa/brain/"):
                picked.update(BRAIN_MAP.get(stem, ("tests/test_butler.py",)))
                continue
            direct = BACKEND_OWN_TESTS.get(stem, f"tests/test_{stem}.py")
            if (repo / direct).is_file():
                picked.add(direct)
            if stem in BACKEND_MAP:
                picked.update(BACKEND_MAP[stem])
            continue

    existing = sorted(t for t in picked if (repo / t).is_file())
    if not existing:
        for fallback in ("tests/test_js_syntax.py", "tests/test_deploy_script.py"):
            if (repo / fallback).is_file():
                existing.append(fallback)
    return existing


# 改了迁移时用来把全部迁移实际跑一遍的最小带库测试（一两秒）：迁移写错了要在上线前发现，不能等到线上 migrate 那一步
MIGRATION_SMOKE = "tests/test_auth.py"


def select_necessary(repo: Path, changed_paths: list[str]) -> list[str]:
    """只挑必要的：这次改到的东西自己的测试。不顺着引用关系往外扩，不带映射表里连带的测试。

    - 动过的测试文件：就跑它自己。测试的辅助模块（fakes.py 这类）和 conftest 改了不连带。
    - tests/ 下的浏览器脚本：跑用 node 调起它的那个 pytest（那就是它自己的测试）。
    - 后端模块 hakoniwa/x.py：同名的 tests/test_x.py；没有同名测试的，取映射表里登记的第一个，保证改了就至少有一个测试在看。
    - 页面脚本和样式 hakoniwa/static/…/foo-bar.js：同名的 tests/test_foo_bar.py（有才跑）；words.js 跑 test_words。
      语法检查不在这里挑，push.sh 和派活脚本另外对每个改到的 .js 跑 node --check。
    - 部署脚本：它自己的测试（push.sh 一类是 test_deploy_script，派活和合并脚本是 test_devloop，采集器和 WSL 侧同理）。
    - 迁移：带一个最小的带库测试，把迁移实际跑一遍。
    """
    picked: set[str] = set()
    index: _RepoIndex | None = None
    for raw in changed_paths:
        p = raw.replace("\\", "/").lstrip("./")
        if not p:
            continue
        if inv_tests := RUNTIME_INVARIANT_MAP.get(p):
            picked.update(inv_tests)
        if p in CHAT_MARKDOWN_PATHS:
            picked.add(CHAT_MARKDOWN_TEST)
        name, stem = Path(p).name, Path(p).stem
        if p.startswith("tests/"):
            if p in ("tests/runtime_invariants/_pg_runtime.py", "tests/runtime_invariants/conftest.py"):
                picked.update(RUNTIME_INVARIANT_FILES)
                continue
            if p.endswith(".py") and name.startswith("test_"):
                picked.add(p)
            elif name in ("conftest.py", "fakes.py"):
                # 全局夹具改动绝不静默跳过，至少跑核心契约与带库烟测
                picked.update(("tests/test_auth.py", "tests/test_server.py", "tests/test_backend_standard.py"))
            elif p.endswith(SCRIPT_EXTS):
                index = index or _RepoIndex(repo)
                picked.update(index.script_tests(p))
            continue
        if p.startswith("frontend/src/"):
            picked.update(("tests/test_space_ask_gate.py", "tests/test_space_shell.py"))
            continue
        if p.startswith("scripts/"):
            own = f"tests/test_{stem.replace('-', '_')}.py"
            picked.add(own if (repo / own).is_file() else "tests/test_deploy_script.py")
            continue
        if p == "docs/user-standards.md":
            picked.add("tests/test_user_standards_sync.py")
            continue
        if p.startswith(("docs/oss-absorption/", "docs/skills/oss-absorption/")):
            picked.add("tests/test_oss_absorption.py")
            continue
        if p.startswith("evalbench/"):
            picked.add("tests/test_self_evolve.py")
            continue
        if p.startswith("deploy/"):
            if p == "deploy/sync-global-agents.py":
                picked.add("tests/test_user_standards_sync.py")
            elif p == "deploy/ingest-gate.sh":
                picked.update(("tests/test_ingest_gate.py", "tests/test_self_evolve.py"))
            elif p.startswith("deploy/hands/"):
                picked.add("tests/test_t3_dispatch.py")
                if name.startswith("self_evolve"):
                    picked.add("tests/test_self_evolve.py")
            elif p.startswith("deploy/mac/") and "collector" in name:
                picked.update(("tests/test_collector_aw.py", "tests/test_collector_screentime.py"))
            elif p == "deploy/mac/music-lyrics-align.py":
                picked.add("tests/test_music_lyrics_offset.py")
            elif p.startswith(("deploy/runtime/", "deploy/wsl/")):
                picked.update((
                    "tests/test_nijika_bridge.py",
                    "tests/test_pi_context_invariants.py",
                    "tests/test_daemon_compaction.py",
                    "tests/test_persona_shared_revocation.py",
                    "tests/test_exit_gate.py",
                    "tests/test_browser_isolation_invariants.py",
                    "tests/test_wave3_prefix_cache_and_compaction.py",
                ))
            else:
                picked.add("tests/test_deploy_script.py")
            own = f"tests/test_{stem.replace('-', '_')}.py"   # deploy/mac/hg-quota-push.py → tests/test_hg_quota_push.py
            if (repo / own).is_file():
                picked.add(own)
            continue
        if p.startswith("hakoniwa/migrations/"):
            picked.add(MIGRATION_SMOKE)
            continue
        if p.startswith("hakoniwa/static/"):
            if name == "words.js":
                picked.add("tests/test_words.py")
            own = f"tests/test_{stem.replace('-', '_')}.py"
            if (repo / own).is_file():
                picked.add(own)
            continue
        if p.startswith("hakoniwa/") and p.endswith(".py"):
            if name == "__init__.py":
                continue
            own = BACKEND_OWN_TESTS.get(stem, f"tests/test_{stem}.py")
            if (repo / own).is_file():
                picked.add(own)
                continue
            mapped = BRAIN_MAP.get(stem, ()) if p.startswith("hakoniwa/brain/") else BACKEND_MAP.get(stem, ())
            if mapped:
                picked.add(mapped[0])
                continue
            # 自动最小必要回退：当无同名测试也未手工登记时，直接查导入图挑选最专一的直接测试（或 1 跳上游必要测试），
            # 既彻底消灭 0 覆盖黑洞，又严格保持每个模块仅 1~2 个必要测试的低验证成本。
            index = index or _RepoIndex(repo)
            index._build_py()
            mod = _module_name(p)
            direct = [
                t
                for t, imps in index.test_imports.items()
                if mod in imps and t not in ALWAYS_RUN and t not in SLOW_BROWSER_SUITES
            ]
            if direct:
                def _specificity(t: str) -> tuple[int, int, int, str]:
                    t_stem = Path(t).stem
                    name_match = 0 if stem in t_stem else 1
                    is_prop = 0 if t.startswith("tests/property/") else 1
                    hk_deps = sum(1 for x in index.test_imports.get(t, ()) if x.startswith("hakoniwa"))
                    return (name_match, is_prop, hk_deps, t)

                direct.sort(key=_specificity)
                picked.add(direct[0])
                # 扫描整个 direct 列表补齐第 1 个互补类型测试（属性测试 <-> 业务测试），绝不只看 direct[1]
                first_is_prop = direct[0].startswith("tests/property/")
                complement = next(
                    (t for t in direct[1:] if t.startswith("tests/property/") != first_is_prop),
                    None,
                )
                if complement:
                    picked.add(complement)
                continue
            # 1 跳上游回退：内部子模块无直接测试时，按调用方依赖数升序选最专一的直接调用方必要测试
            importers_sorted = sorted(
                index.importers.get(mod, ()),
                key=lambda im: (len(index.imports_of.get(im, ())), im),
            )
            for importer in importers_sorted:
                imp_rel = index.mods.get(importer)
                if not imp_rel or imp_rel == p:
                    continue
                imp_stem = Path(imp_rel).stem
                imp_own = BACKEND_OWN_TESTS.get(imp_stem, f"tests/test_{imp_stem}.py")
                if (repo / imp_own).is_file():
                    picked.add(imp_own)
                    break
                imp_map = BRAIN_MAP.get(imp_stem, ()) if imp_rel.startswith("hakoniwa/brain/") else BACKEND_MAP.get(imp_stem, ())
                if imp_map and (repo / imp_map[0]).is_file():
                    picked.add(imp_map[0])
                    break
    return sorted(t for t in picked if (repo / t).is_file())


def with_always_run(repo: Path, selected: list[str]) -> list[str]:
    """挑出来的测试之外，再带上每次必跑的那几个（文件在才带）。"""
    return sorted(set(selected) | {t for t in ALWAYS_RUN if (repo / t).is_file()})


def tests_need_database(repo: Path, test_paths: list[str]) -> bool:
    """用 AST 精确检测测试是否依赖数据库（直接/传递 fixture、autouse、usefixtures 或直连 PG），不误伤字符串字面量与注释。"""
    for rel in test_paths:
        fp = repo / rel
        if not fp.is_file():
            continue
        src = fp.read_text(encoding="utf-8", errors="ignore")
        try:
            tree = ast.parse(src, filename=str(fp))
        except SyntaxError:
            if DB_FIXTURE_RE.search(src):
                return True
            continue

        fixture_deps: dict[str, set[str]] = {}
        autouse_fixtures: set[str] = set()
        test_arg_names: set[str] = set()
        usefixture_names: set[str] = set()

        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                if isinstance(fn, ast.Name) and fn.id in ("create_pool", "get_pg_runtime"):
                    return True
                if isinstance(fn, ast.Attribute):
                    if fn.attr in ("create_pool", "get_pg_runtime"):
                        return True
                    if fn.attr == "connect" and isinstance(fn.value, ast.Name) and fn.value.id == "asyncpg":
                        return True
                    if fn.attr == "usefixtures":
                        for arg in node.args:
                            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                                usefixture_names.add(arg.value)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                params = {a.arg for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)}
                if node.name.startswith("test_"):
                    test_arg_names |= params
                for dec in node.decorator_list:
                    target = dec.func if isinstance(dec, ast.Call) else dec
                    if isinstance(target, ast.Attribute) and target.attr == "fixture":
                        fixture_deps[node.name] = params
                        if isinstance(dec, ast.Call):
                            for kw in dec.keywords:
                                if kw.arg == "autouse" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                                    autouse_fixtures.add(node.name)

        db_names = {"pool", "clean", "fresh_schema", "pg_runtime", "rt_clean"}
        changed = True
        while changed:
            changed = False
            for fname, deps in fixture_deps.items():
                if fname not in db_names and (deps & db_names):
                    db_names.add(fname)
                    changed = True

        if (autouse_fixtures & db_names) or (usefixture_names & db_names) or (test_arg_names & db_names):
            return True
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".", help="仓库根目录")
    ap.add_argument("--base", default="", help="对比基准 commit/ref")
    ap.add_argument("--include-dirty", action="store_true", help="同时纳入未提交的工作区改动")
    ap.add_argument("--needs-db", action="store_true", help="输出受影响测试是否需要数据库（1 或 0）")
    ap.add_argument("--changed-js", action="store_true", help="仅输出本次改动的静态 .js 文件")
    ap.add_argument("--wide", action="store_true", help="顺着引用关系把连带的测试也挑上（默认只挑必要的）")
    args = ap.parse_args(argv)

    repo = Path(args.repo).resolve()
    changed = collect_changed_files(repo, args.base or None, include_dirty=args.include_dirty)

    if args.changed_js:
        for p in changed:
            if p.startswith("hakoniwa/static/") and p.endswith(".js") and (repo / p).is_file():
                print(p)
        return 0

    selected = with_always_run(repo, (select_tests_for_paths if args.wide else select_necessary)(repo, changed))
    if args.needs_db:
        print("1" if tests_need_database(repo, selected) else "0")
        return 0

    for t in selected:
        print(t)
    return 0


if __name__ == "__main__":
    sys.exit(main())
