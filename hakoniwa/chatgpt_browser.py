"""Optional resident-browser policy adapter (disabled by default in the open-source distribution)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

DEFAULT_NAMED_PROFILES: tuple[str, ...] = ()
_ACTIVE_PROFILE = ""


def enabled() -> bool:
    return False


def project_name() -> str:
    return ""


def profiles_root() -> Path:
    return Path.home() / ".hakoniwa" / "browser-profiles"


def clean_profile_name(name: str) -> str:
    return "".join(c for c in str(name or "").strip().lower() if c.isalnum() or c in "-_")


def profile_dir(name: str = "") -> Path:
    slug = clean_profile_name(name) or "default"
    return profiles_root() / slug


def set_active_profile(name: str = "") -> str:
    global _ACTIVE_PROFILE
    _ACTIVE_PROFILE = clean_profile_name(name)
    return _ACTIVE_PROFILE


def reset_active_profile() -> None:
    global _ACTIVE_PROFILE
    _ACTIVE_PROFILE = ""


def active_profile() -> str:
    return _ACTIVE_PROFILE


def guardrail_text() -> str:
    return ""


def page_data_line() -> str:
    return ""


def clean_login_url(url: str) -> str:
    return str(url or "").strip()


def login_open_prompt(*args: Any, **kwargs: Any) -> str:
    return ""


def login_resume_prompt(*args: Any, **kwargs: Any) -> str:
    return ""


def resolve_mode(*args: Any, **kwargs: Any) -> str:
    return "disabled"


def browser_lane_flags(*args: Any, **kwargs: Any) -> list[str]:
    return []


def navigation_block(*args: Any, **kwargs: Any) -> str:
    return ""


def consult_unavailable() -> str:
    return "Resident browser integration is not enabled (HAKONIWA_RESIDENT_BROWSER)."


def subconscious_guard(resident: bool, consult: bool, *, profile: str = "") -> str:
    return ""


def official_chrome_executable() -> str:
    return ""


def login_argv(*args: Any, **kwargs: Any) -> list[str]:
    return []


def open_login_window(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return {"ok": False, "error": "Resident browser integration is disabled."}


def maybe_open_login_window(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return {"ok": False, "error": "Resident browser integration is disabled."}
