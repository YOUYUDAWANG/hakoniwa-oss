import importlib.util
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).parents[1]


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_only_explicit_long_account_quota_is_terminal():
    plugin = load(ROOT / "deploy/runtime/quota_recovery/__init__.py")
    reset = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
    detail = {"reason": "QUOTA_EXHAUSTED", "domain": "cloudcode-pa.googleapis.com",
              "metadata": {"quotaResetTimeStamp": reset}}
    body = {"error": {"status": "RESOURCE_EXHAUSTED", "details": [detail]}}
    result = plugin.classify_quota(status_code=429, error_body=body)
    assert result["retryable"] is False and result["should_fallback"] is True
    assert result["should_rotate_credential"] is False
    assert result["error_context"]["reset_at"] == reset
    assert plugin.classify_quota(status_code=403, error_body=body) is None
    assert plugin.classify_quota(status_code=429, error_body={"message": "quota exhausted"}) is None
    detail["metadata"]["quotaResetTimeStamp"] = (datetime.now(timezone.utc) + timedelta(seconds=40)).isoformat()
    assert plugin.classify_quota(status_code=429, error_body=body) is None
    detail["metadata"]["quotaResetTimeStamp"] = "invalid"
    assert plugin.classify_quota(status_code=429, error_body=body) is None
    wrapped = {"error": {"code": "model_cooldown", "provider": "antigravity",
                         "last_upstream_error": "Individual quota reached. ...", "reset_seconds": 88716}}
    assert plugin.classify_quota(status_code=429, error_body=wrapped)["retryable"] is False
    wrapped["error"]["last_upstream_error"] = "Server temporarily overloaded"
    assert plugin.classify_quota(status_code=429, error_body=wrapped) is None


def test_gearshift_preserves_native_fallback_cooldown():
    daemon = load(ROOT / "deploy/runtime/nijika_hermes_daemon.py")
    tb = load(ROOT / "deploy/runtime/nijika_turn_blocks.py")
    agent = SimpleNamespace(model="grok-4.7", _fallback_activated=True,
                            _rate_limited_until=time.monotonic() + 3600)
    assert daemon.ensure_agent_model(agent, "gemini-4-carbon-high") == "grok-4.7"
    # 用户显式手动切模型（force_explicit=True）时清除旧冷却并原地切换，共用同一会话
    assert daemon.ensure_agent_model(agent, "gpt-6.2-sol", force_explicit=True) == "gpt-6.2-sol"
    assert agent._fallback_activated is False and agent._rate_limited_until == 0
    # chat_model 存在时即使带 effort=fast 也不弹回旧 fast_model
    assert daemon.select_turn_model(
        kind="user_chat", job="ask", prompt="早",
        context={"chat_model": "grok-4.7", "effort": "fast"},
        fast_model="gpt-6.2-sol", deep_model="gpt-6.2-sol",
    ) == "grok-4.7"
    assert tb.normalize_reasoning_config("grok-4.7", "none") == {"enabled": True, "effort": "low"}
    assert tb.normalize_reasoning_config("gpt-6.2-sol", "none") == {"enabled": True, "effort": "none"}
    agent._rate_limited_until = 0
    assert daemon.ensure_agent_model(agent, "gemini-4-carbon-low") == "gemini-4-carbon-low"


GATEWAY_503 = {"error": {"message": "auth_unavailable: no auth available (providers=antigravity, model=gemini-4-carbon-low; "
                                    "last upstream error: {\n  \"error\": {\n    \"code\": 403,\n    \"message\": \"This service has been disabled"}}
UPSTREAM_403 = {"error": {"code": 403, "message": "This service has been disabled in this account for violation of Terms of Service. "
                                                  "Please submit an appeal to continue using this product.", "status": "PERMISSION_DENIED"}}


def test_upstream_account_unavailable_falls_back_at_once():
    """回归：2026-11-15 网关对整个 gemini 家族回 503 auth_unavailable，Hermes 当过载每次等 600 秒重试，对话等满 300 秒超时。"""
    plugin = load(ROOT / "deploy/runtime/quota_recovery/__init__.py")
    for status, body in ((503, GATEWAY_503), (403, UPSTREAM_403)):
        r = plugin.classify_quota(status_code=status, error_body=body)
        assert r and r["should_fallback"] is True and r["retryable"] is False and r["reason"] == "upstream_blocked"
    assert plugin.classify_quota(status_code=503, error_body={"error": {"message": "Server temporarily overloaded"}}) is None
    assert plugin.classify_quota(status_code=500, error_body=GATEWAY_503) is None


def test_health_check_switches_to_grok_when_gemini_auth_is_unavailable():
    daemon = load(ROOT / "deploy/runtime/nijika_hermes_daemon.py")
    now = [100.0]

    def probe(model):
        if model.startswith("gemini"):
            raise RuntimeError(f"Error code: 503 - {GATEWAY_503}")

    chain = ("grok-4.7", "gemini-4-argon-high", "gemini-4-argon-low")
    health = daemon.ModelHealth(probe, fallbacks={"gemini-4-carbon-low": chain, "gemini-4-carbon-high": chain}, clock=lambda: now[0])
    for m in ("gemini-4-carbon-low", "gemini-4-carbon-high", "gemini-4-argon-high", "gemini-4-argon-low", "grok-4.7"):
        health.check(m)
    assert health.pick("gemini-4-carbon-low") == "grok-4.7"
    assert health.pick("gemini-4-carbon-high") == "grok-4.7"


def _iso(delta):
    return (datetime.now(timezone.utc) + delta).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def test_aistudio_plugin_cooldown_falls_back_at_once():
    """回归：2026-11-15 虹夏改走网关 HG 的 AI Studio 插件（studio/ 前缀），额度用完时插件回 429「cooling down until …」，
    原规则只认 Antigravity 的格式，Hermes 会当普通限流每次等 600 秒。"""
    plugin = load(ROOT / "deploy/runtime/quota_recovery/__init__.py")
    until = _iso(timedelta(hours=9))
    scheduler = {"error": {"message": f"all AI Studio accounts for model gemini-4-carbon are cooling down until {until} "
                                      "(每日限额: AI Studio GenerateContent 返回 HTTP 429、协议错误码 8: quota)",
                           "code": "rate_limit_exceeded"}}
    r = plugin.classify_quota(status_code=429, error_body=scheduler)
    assert r and r["retryable"] is False and r["should_fallback"] is True and r["reason"] == "billing"
    assert r["error_context"]["reset_at"].startswith(until[:16])

    local = (datetime.now(timezone.utc) + timedelta(hours=5)).astimezone(timezone(timedelta(hours=9)))
    pool = {"error": {"message": f"模型 gemini-4-carbon 的可用账户均在冷却，最早恢复时间 {local.replace(microsecond=0).isoformat()}；每日限额"}}
    assert plugin.classify_quota(status_code=429, error_body=pool)["should_fallback"] is True

    # 分钟级限流（恢复在 5 分钟内）照常交给 Hermes 重试，不切备用
    short = {"error": {"message": f"all AI Studio accounts for model gemini-4-carbon are cooling down until {_iso(timedelta(minutes=2))} (分钟限额)"}}
    assert plugin.classify_quota(status_code=429, error_body=short) is None

    # 第一次耗尽：上游原文 + Retry-After 头
    first = {"error": {"message": "AI Studio GenerateContent 返回 HTTP 429、协议错误码 8: Resource has been exhausted"}}
    err = SimpleNamespace(response=SimpleNamespace(headers={"retry-after": "30000"}))
    assert plugin.classify_quota(status_code=429, error_body=first, error=err)["should_fallback"] is True
    assert plugin.classify_quota(status_code=429, error_body=first) is None
    err.response.headers = {"retry-after": "40"}
    assert plugin.classify_quota(status_code=429, error_body=first, error=err) is None

    # 账号被上游拒绝的冷却走「上游不可用」
    rejected = {"error": {"message": f"all AI Studio accounts for model gemini-4-carbon are cooling down until {until} (权限拒绝: PERMISSION_DENIED)"}}
    assert plugin.classify_quota(status_code=503, error_body=rejected)["reason"] == "upstream_blocked"
    # 别的 429 不受影响
    assert plugin.classify_quota(status_code=429, error_body={"error": {"message": "Too many requests"}}) is None


def test_health_check_never_probes_studio_models():
    """回归：2026-11-15 studio/ 模型按「每模型每天多少次请求」计额度，每 5 分钟一次的 1 token 探测一天就耗掉几百次。"""
    daemon = load(ROOT / "deploy/runtime/nijika_hermes_daemon.py")
    probed = []
    health = daemon.ModelHealth(probed.append, fallbacks={"studio/gemini-4-carbon-low": ("grok-4.7",)}, clock=lambda: 1000.0)
    watched = health.watched(["studio/gemini-4-carbon-low", "studio/gemini-4-carbon-high"])
    assert "studio/gemini-4-carbon-low" in watched and "grok-4.7" in watched
    assert health.due(watched) == ["grok-4.7"]
    assert health.pick("studio/gemini-4-carbon-low") == "studio/gemini-4-carbon-low"
