"""领域提供器注册表（核心底层解耦契约，零业务域导入）。

用于在箱庭核心模块（如 cellar / data_sources）与可独立拆仓的消费域（如 Books）之间建立依赖反转边界：
- 消费域模块导入时主动注册自身查询与探针回调；
- 核心模块只依赖本注册表，不直接 import 消费域模块，也不硬编码消费域数据表 SQL；
- 当消费域未注册（例如独立拆仓后以独立服务运行）时，核心模块按约定平滑降级。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import asyncpg

CellarSheetFn = Callable[[asyncpg.Connection, str], Awaitable[dict[str, Any] | None]]
CellarSearchFn = Callable[
    [asyncpg.Connection, list[str], int, Callable[[str, list[str]], bool]],
    Awaitable[list[dict[str, Any]]],
]
SourceLatestFn = Callable[[asyncpg.Connection], Awaitable[Any]]
ExcerptsListByOriginsFn = Callable[[asyncpg.Connection, list[str], int], Awaitable[list[dict[str, Any]]]]
ExcerptsSaveThoughtFn = Callable[[asyncpg.Connection, Any, dict[str, Any]], Awaitable[dict[str, Any]]]
RecallProviderFn = Callable[..., Awaitable[list[dict[str, Any]]]]
QueueItemsProviderFn = Callable[[asyncpg.Connection, str, int], Awaitable[list[dict[str, Any]]]]
DayPageReaderFn = Callable[[asyncpg.Connection, Any, Any], Awaitable[dict[str, Any] | None]]
PersonaPromptFn = Callable[[], str]
LiveSessionProbeFn = Callable[[asyncpg.Connection, str], Awaitable[set[str]]]
MaintainCardBridgeFn = Callable[[asyncpg.Connection, Any, Any, dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class CellarDomainProvider:
    kinds: frozenset[str]
    sheet_fn: CellarSheetFn
    search_fn: CellarSearchFn


@dataclass(frozen=True)
class ExcerptsBridge:
    list_by_origins_fn: ExcerptsListByOriginsFn
    save_fn: ExcerptsSaveThoughtFn


@dataclass(frozen=True)
class ControlParkBridge:
    park_fn: Callable[..., None]
    claim_fn: Callable[..., dict[str, Any] | None]


@dataclass(frozen=True)
class WebGuardBridge:
    validate_public_url_fn: Callable[..., tuple[str, list[str]]]
    is_gated_response_fn: Callable[..., bool]
    blocked_error_cls: type[Exception]
    max_redirect_hops: int = 3


@dataclass(frozen=True)
class AtelierSongArtHooks:
    band_materials_fn: Callable[[], list[dict[str, Any]]] | None = None
    normalize_idea_cast_fn: Callable[[Any], Any] | None = None
    canonical_sheet_bytes_fn: Callable[[str], bytes | None] | None = None
    fetch_unreconciled_jobs_fn: Callable[[asyncpg.Connection], Awaitable[list[Any]]] | None = None
    on_job_finished_fn: Callable[..., Awaitable[None]] | None = None
    delete_song_art_image_fn: Callable[[Any, asyncpg.Connection, int], Awaitable[dict[str, Any]]] | None = None
    cleanup_image_refs_fn: Callable[[asyncpg.Connection, int], Awaitable[None]] | None = None


@dataclass(frozen=True)
class MusicAnalyticsProviders:
    techo_plays_fn: Callable[[asyncpg.Connection, Any, Any, int], Awaitable[list[Any]]] | None = None
    techo_lookback_stats_fn: Callable[[asyncpg.Connection, Any, Any], Awaitable[dict[str, Any] | None]] | None = None
    feedback_summary_fn: Callable[[asyncpg.Connection, float], Awaitable[dict[str, Any]]] | None = None
    feedback_early_skips_fn: Callable[[asyncpg.Connection, Any, float, int], Awaitable[list[Any]]] | None = None
    memory_film_plays_fn: Callable[[asyncpg.Connection, str, Any, int], Awaitable[list[Any]]] | None = None
    memory_film_notes_fn: Callable[[asyncpg.Connection, Any, str, list[str], int], Awaitable[dict[str, list[str]]]] | None = None
    memory_film_art_fn: Callable[[asyncpg.Connection, list[str], int], Awaitable[dict[str, str]]] | None = None
    song_key_fn: Callable[[str, str], str] | None = None


@dataclass(frozen=True)
class MailFinanceHooks:
    fetch_related_context_fn: Callable[..., Awaitable[tuple[dict[int, list[str]], dict[int, dict[str, tuple[str, Any]]]]]]
    save_charge_fn: Callable[..., Awaitable[str]]
    link_subscription_notice_fn: Callable[..., Awaitable[None]]
    post_extract_events_fn: Callable[..., Awaitable[dict[str, int]]]
    close_todo_group_cards_fn: Callable[[asyncpg.Connection, list[str]], Awaitable[None]]
    count_active_charges_fn: Callable[[asyncpg.Connection], Awaitable[int]]
    remind_muted_blocks_fn: Callable[[str, bool], bool]


@dataclass(frozen=True)
class MailCalendarHooks:
    check_ics_conflicts_fn: Callable[[asyncpg.Connection, Any, dict[str, Any]], Awaitable[list[dict[str, Any]]]]
    upsert_mail_ics_invite_fn: Callable[..., Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class MailContactsHooks:
    list_people_contact_emails_fn: Callable[..., Awaitable[list[tuple[str, str]]]]
    known_person_emails_fn: Callable[[asyncpg.Connection, Any], Awaitable[set[str]]]


@dataclass(frozen=True)
class MailInfoWriter:
    reopen_done_fn: Callable[[asyncpg.Connection, list[str]], Awaitable[int]]
    suppress_action_fn: Callable[[asyncpg.Connection, str], Awaitable[None]]
    mark_jimoty_done_by_ids_fn: Callable[[asyncpg.Connection, list[str]], Awaitable[list[tuple[str, str]]]]
    mark_jimoty_done_by_post_ref_fn: Callable[[asyncpg.Connection, str, Any], Awaitable[list[tuple[str, str]]]]
    mark_jimoty_legacy_done_fn: Callable[[asyncpg.Connection, str, str], Awaitable[None]]
    update_order_ref_fn: Callable[[asyncpg.Connection, str, str], Awaitable[None]]
    collapse_older_post_todos_fn: Callable[[asyncpg.Connection, str, str, Any], Awaitable[None]]


@dataclass(frozen=True)
class MailProjectionProvider:
    info_fn: Callable[..., Awaitable[list[dict[str, Any]]]] | None = None
    info_today_fn: Callable[..., Awaitable[dict[str, Any]]] | None = None
    todo_groups_fn: Callable[..., Awaitable[list[dict[str, Any]]]] | None = None
    mailbox_today_fn: Callable[..., Awaitable[dict[str, Any]]] | None = None
    outbox_fn: Callable[..., Awaitable[dict[str, Any]]] | None = None
    fetch_indexed_candidates_fn: Callable[..., Awaitable[tuple[list[Any], bool]]] | None = None
    max_doc_tokens: int = 512


_CELLAR_PROVIDERS: dict[str, CellarDomainProvider] = {}
_SOURCE_PROBES: dict[str, SourceLatestFn] = {}
_EXCERPTS_BRIDGE: ExcerptsBridge | None = None
_RECALL_PROVIDERS: dict[str, RecallProviderFn] = {}
_QUEUE_PROVIDERS: dict[str, QueueItemsProviderFn] = {}
_DAY_PAGE_READER: DayPageReaderFn | None = None
_PERSONA_PROMPT_FN: PersonaPromptFn | None = None
_CONTROL_PARK_BRIDGE: ControlParkBridge | None = None
_WEB_GUARD_BRIDGE: WebGuardBridge | None = None
_ATELIER_SONG_ART_HOOKS: AtelierSongArtHooks | None = None
_MUSIC_ANALYTICS_PROVIDERS: MusicAnalyticsProviders | None = None
_LIVE_SESSION_PROBES: dict[str, LiveSessionProbeFn] = {}
_MAINTAIN_CARD_BRIDGE: MaintainCardBridgeFn | None = None
_MAIL_FINANCE_HOOKS: MailFinanceHooks | None = None
_MAIL_CALENDAR_HOOKS: MailCalendarHooks | None = None
_MAIL_CONTACTS_HOOKS: MailContactsHooks | None = None
_MAIL_INFO_WRITER: MailInfoWriter | None = None
_MAIL_PROJECTION_PROVIDER: MailProjectionProvider | None = None


def register_cellar_provider(
    name: str,
    *,
    kinds: tuple[str, ...],
    sheet_fn: CellarSheetFn,
    search_fn: CellarSearchFn,
) -> None:
    _CELLAR_PROVIDERS[name] = CellarDomainProvider(
        kinds=frozenset(k.strip().lower() for k in kinds if k.strip()),
        sheet_fn=sheet_fn,
        search_fn=search_fn,
    )


def unregister_cellar_provider(name: str) -> None:
    _CELLAR_PROVIDERS.pop(name, None)


def get_cellar_provider_for_kind(kind: str) -> CellarDomainProvider | None:
    norm = (kind or "").strip().lower()
    for provider in _CELLAR_PROVIDERS.values():
        if norm in provider.kinds:
            return provider
    return None


def iter_cellar_providers() -> tuple[CellarDomainProvider, ...]:
    return tuple(_CELLAR_PROVIDERS.values())


def register_source_probe(key: str, fn: SourceLatestFn) -> None:
    _SOURCE_PROBES[key] = fn


def unregister_source_probe(key: str) -> None:
    _SOURCE_PROBES.pop(key, None)


def get_source_probe(key: str) -> SourceLatestFn | None:
    return _SOURCE_PROBES.get(key)


def register_excerpts_bridge(
    *,
    list_by_origins_fn: ExcerptsListByOriginsFn,
    save_fn: ExcerptsSaveThoughtFn,
) -> None:
    global _EXCERPTS_BRIDGE
    _EXCERPTS_BRIDGE = ExcerptsBridge(
        list_by_origins_fn=list_by_origins_fn,
        save_fn=save_fn,
    )


def unregister_excerpts_bridge() -> None:
    global _EXCERPTS_BRIDGE
    _EXCERPTS_BRIDGE = None


def get_excerpts_bridge() -> ExcerptsBridge | None:
    return _EXCERPTS_BRIDGE


def register_recall_provider(domain: str, fn: RecallProviderFn) -> None:
    norm = (domain or "").strip().lower()
    if norm:
        _RECALL_PROVIDERS[norm] = fn


def unregister_recall_provider(domain: str) -> None:
    _RECALL_PROVIDERS.pop((domain or "").strip().lower(), None)


def get_recall_provider(domain: str) -> RecallProviderFn | None:
    return _RECALL_PROVIDERS.get((domain or "").strip().lower())


def register_queue_provider(key: str, fn: QueueItemsProviderFn) -> None:
    norm = (key or "").strip().lower()
    if norm:
        _QUEUE_PROVIDERS[norm] = fn


def unregister_queue_provider(key: str) -> None:
    _QUEUE_PROVIDERS.pop((key or "").strip().lower(), None)


def get_queue_provider(key: str) -> QueueItemsProviderFn | None:
    return _QUEUE_PROVIDERS.get((key or "").strip().lower())


def register_day_page_reader(fn: DayPageReaderFn) -> None:
    global _DAY_PAGE_READER
    _DAY_PAGE_READER = fn


def unregister_day_page_reader() -> None:
    global _DAY_PAGE_READER
    _DAY_PAGE_READER = None


def get_day_page_reader() -> DayPageReaderFn | None:
    return _DAY_PAGE_READER


def register_persona_prompt(fn: PersonaPromptFn) -> None:
    global _PERSONA_PROMPT_FN
    _PERSONA_PROMPT_FN = fn


def unregister_persona_prompt() -> None:
    global _PERSONA_PROMPT_FN
    _PERSONA_PROMPT_FN = None


def get_persona_prompt() -> str | None:
    return _PERSONA_PROMPT_FN() if _PERSONA_PROMPT_FN is not None else None


def register_control_park(*, park_fn: Callable[..., None], claim_fn: Callable[..., dict[str, Any] | None]) -> None:
    global _CONTROL_PARK_BRIDGE
    _CONTROL_PARK_BRIDGE = ControlParkBridge(park_fn=park_fn, claim_fn=claim_fn)


def unregister_control_park() -> None:
    global _CONTROL_PARK_BRIDGE
    _CONTROL_PARK_BRIDGE = None


def get_control_park() -> ControlParkBridge | None:
    return _CONTROL_PARK_BRIDGE


def register_web_guard(
    *,
    validate_public_url_fn: Callable[..., tuple[str, list[str]]],
    is_gated_response_fn: Callable[..., bool],
    blocked_error_cls: type[Exception],
    max_redirect_hops: int = 3,
) -> None:
    global _WEB_GUARD_BRIDGE
    _WEB_GUARD_BRIDGE = WebGuardBridge(
        validate_public_url_fn=validate_public_url_fn,
        is_gated_response_fn=is_gated_response_fn,
        blocked_error_cls=blocked_error_cls,
        max_redirect_hops=max_redirect_hops,
    )


def unregister_web_guard() -> None:
    global _WEB_GUARD_BRIDGE
    _WEB_GUARD_BRIDGE = None


def get_web_guard() -> WebGuardBridge | None:
    return _WEB_GUARD_BRIDGE


def register_atelier_song_art_hooks(
    *,
    band_materials_fn: Callable[[], list[dict[str, Any]]] | None = None,
    normalize_idea_cast_fn: Callable[[Any], Any] | None = None,
    canonical_sheet_bytes_fn: Callable[[str], bytes | None] | None = None,
    fetch_unreconciled_jobs_fn: Callable[[asyncpg.Connection], Awaitable[list[Any]]] | None = None,
    on_job_finished_fn: Callable[..., Awaitable[None]] | None = None,
    delete_song_art_image_fn: Callable[[Any, asyncpg.Connection, int], Awaitable[dict[str, Any]]] | None = None,
    cleanup_image_refs_fn: Callable[[asyncpg.Connection, int], Awaitable[None]] | None = None,
) -> None:
    global _ATELIER_SONG_ART_HOOKS
    cur = _ATELIER_SONG_ART_HOOKS
    _ATELIER_SONG_ART_HOOKS = AtelierSongArtHooks(
        band_materials_fn=band_materials_fn if band_materials_fn is not None else (cur.band_materials_fn if cur else None),
        normalize_idea_cast_fn=normalize_idea_cast_fn if normalize_idea_cast_fn is not None else (cur.normalize_idea_cast_fn if cur else None),
        canonical_sheet_bytes_fn=canonical_sheet_bytes_fn if canonical_sheet_bytes_fn is not None else (cur.canonical_sheet_bytes_fn if cur else None),
        fetch_unreconciled_jobs_fn=fetch_unreconciled_jobs_fn if fetch_unreconciled_jobs_fn is not None else (cur.fetch_unreconciled_jobs_fn if cur else None),
        on_job_finished_fn=on_job_finished_fn if on_job_finished_fn is not None else (cur.on_job_finished_fn if cur else None),
        delete_song_art_image_fn=delete_song_art_image_fn if delete_song_art_image_fn is not None else (cur.delete_song_art_image_fn if cur else None),
        cleanup_image_refs_fn=cleanup_image_refs_fn if cleanup_image_refs_fn is not None else (cur.cleanup_image_refs_fn if cur else None),
    )


def unregister_atelier_song_art_hooks() -> None:
    global _ATELIER_SONG_ART_HOOKS
    _ATELIER_SONG_ART_HOOKS = None


def get_atelier_song_art_hooks() -> AtelierSongArtHooks | None:
    return _ATELIER_SONG_ART_HOOKS


def register_live_session_probe(surface: str, fn: LiveSessionProbeFn) -> None:
    norm = (surface or "").strip().lower()
    if norm:
        _LIVE_SESSION_PROBES[norm] = fn


def unregister_live_session_probe(surface: str) -> None:
    _LIVE_SESSION_PROBES.pop((surface or "").strip().lower(), None)


def get_live_session_probe(surface: str) -> LiveSessionProbeFn | None:
    return _LIVE_SESSION_PROBES.get((surface or "").strip().lower())


def register_maintain_card_bridge(fn: MaintainCardBridgeFn) -> None:
    global _MAINTAIN_CARD_BRIDGE
    _MAINTAIN_CARD_BRIDGE = fn


def unregister_maintain_card_bridge() -> None:
    global _MAINTAIN_CARD_BRIDGE
    _MAINTAIN_CARD_BRIDGE = None


def get_maintain_card_bridge() -> MaintainCardBridgeFn | None:
    return _MAINTAIN_CARD_BRIDGE


def register_music_analytics_providers(
    *,
    techo_plays_fn: Callable[[asyncpg.Connection, Any, Any, int], Awaitable[list[Any]]] | None = None,
    techo_lookback_stats_fn: Callable[[asyncpg.Connection, Any, Any], Awaitable[dict[str, Any] | None]] | None = None,
    feedback_summary_fn: Callable[[asyncpg.Connection, float], Awaitable[dict[str, Any]]] | None = None,
    feedback_early_skips_fn: Callable[[asyncpg.Connection, Any, float, int], Awaitable[list[Any]]] | None = None,
    memory_film_plays_fn: Callable[[asyncpg.Connection, str, Any, int], Awaitable[list[Any]]] | None = None,
    memory_film_notes_fn: Callable[[asyncpg.Connection, Any, str, list[str], int], Awaitable[dict[str, list[str]]]] | None = None,
    memory_film_art_fn: Callable[[asyncpg.Connection, list[str], int], Awaitable[dict[str, str]]] | None = None,
    song_key_fn: Callable[[str, str], str] | None = None,
) -> None:
    global _MUSIC_ANALYTICS_PROVIDERS
    cur = _MUSIC_ANALYTICS_PROVIDERS
    _MUSIC_ANALYTICS_PROVIDERS = MusicAnalyticsProviders(
        techo_plays_fn=techo_plays_fn if techo_plays_fn is not None else (cur.techo_plays_fn if cur else None),
        techo_lookback_stats_fn=techo_lookback_stats_fn if techo_lookback_stats_fn is not None else (cur.techo_lookback_stats_fn if cur else None),
        feedback_summary_fn=feedback_summary_fn if feedback_summary_fn is not None else (cur.feedback_summary_fn if cur else None),
        feedback_early_skips_fn=feedback_early_skips_fn if feedback_early_skips_fn is not None else (cur.feedback_early_skips_fn if cur else None),
        memory_film_plays_fn=memory_film_plays_fn if memory_film_plays_fn is not None else (cur.memory_film_plays_fn if cur else None),
        memory_film_notes_fn=memory_film_notes_fn if memory_film_notes_fn is not None else (cur.memory_film_notes_fn if cur else None),
        memory_film_art_fn=memory_film_art_fn if memory_film_art_fn is not None else (cur.memory_film_art_fn if cur else None),
        song_key_fn=song_key_fn if song_key_fn is not None else (cur.song_key_fn if cur else None),
    )


def unregister_music_analytics_providers() -> None:
    global _MUSIC_ANALYTICS_PROVIDERS
    _MUSIC_ANALYTICS_PROVIDERS = None


def get_music_analytics_providers() -> MusicAnalyticsProviders | None:
    return _MUSIC_ANALYTICS_PROVIDERS


def register_mail_finance_hooks(hooks: MailFinanceHooks) -> None:
    global _MAIL_FINANCE_HOOKS
    _MAIL_FINANCE_HOOKS = hooks


def unregister_mail_finance_hooks() -> None:
    global _MAIL_FINANCE_HOOKS
    _MAIL_FINANCE_HOOKS = None


def get_mail_finance_hooks() -> MailFinanceHooks | None:
    return _MAIL_FINANCE_HOOKS


def register_mail_calendar_hooks(hooks: MailCalendarHooks) -> None:
    global _MAIL_CALENDAR_HOOKS
    _MAIL_CALENDAR_HOOKS = hooks


def unregister_mail_calendar_hooks() -> None:
    global _MAIL_CALENDAR_HOOKS
    _MAIL_CALENDAR_HOOKS = None


def get_mail_calendar_hooks() -> MailCalendarHooks | None:
    return _MAIL_CALENDAR_HOOKS


def register_mail_contacts_hooks(hooks: MailContactsHooks) -> None:
    global _MAIL_CONTACTS_HOOKS
    _MAIL_CONTACTS_HOOKS = hooks


def unregister_mail_contacts_hooks() -> None:
    global _MAIL_CONTACTS_HOOKS
    _MAIL_CONTACTS_HOOKS = None


def get_mail_contacts_hooks() -> MailContactsHooks | None:
    return _MAIL_CONTACTS_HOOKS


def register_mail_info_writer(writer: MailInfoWriter) -> None:
    global _MAIL_INFO_WRITER
    _MAIL_INFO_WRITER = writer


def unregister_mail_info_writer() -> None:
    global _MAIL_INFO_WRITER
    _MAIL_INFO_WRITER = None


def get_mail_info_writer() -> MailInfoWriter | None:
    return _MAIL_INFO_WRITER


def register_mail_projection_provider(
    *,
    info_fn: Callable[..., Awaitable[list[dict[str, Any]]]] | None = None,
    info_today_fn: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    todo_groups_fn: Callable[..., Awaitable[list[dict[str, Any]]]] | None = None,
    mailbox_today_fn: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    outbox_fn: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    fetch_indexed_candidates_fn: Callable[..., Awaitable[tuple[list[Any], bool]]] | None = None,
    max_doc_tokens: int | None = None,
) -> None:
    global _MAIL_PROJECTION_PROVIDER
    cur = _MAIL_PROJECTION_PROVIDER
    _MAIL_PROJECTION_PROVIDER = MailProjectionProvider(
        info_fn=info_fn if info_fn is not None else (cur.info_fn if cur else None),
        info_today_fn=info_today_fn if info_today_fn is not None else (cur.info_today_fn if cur else None),
        todo_groups_fn=todo_groups_fn if todo_groups_fn is not None else (cur.todo_groups_fn if cur else None),
        mailbox_today_fn=mailbox_today_fn if mailbox_today_fn is not None else (cur.mailbox_today_fn if cur else None),
        outbox_fn=outbox_fn if outbox_fn is not None else (cur.outbox_fn if cur else None),
        fetch_indexed_candidates_fn=(
            fetch_indexed_candidates_fn
            if fetch_indexed_candidates_fn is not None
            else (cur.fetch_indexed_candidates_fn if cur else None)
        ),
        max_doc_tokens=max_doc_tokens if max_doc_tokens is not None else (cur.max_doc_tokens if cur else 512),
    )


def unregister_mail_projection_provider() -> None:
    global _MAIL_PROJECTION_PROVIDER
    _MAIL_PROJECTION_PROVIDER = None


def get_mail_projection_provider() -> MailProjectionProvider | None:
    return _MAIL_PROJECTION_PROVIDER
