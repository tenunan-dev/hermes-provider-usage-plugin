# plugin_api.py — backend for the provider-balance desktop plugin.
# Mounted by the gateway at /api/plugins/provider-balance/*.
# Reads provider credentials from local Hermes env/auth files at request
# time; never logs secrets.
#
# Provider adapters return a normalised dict:
#   {"id", "label", "kind": "balance"|"usage", "value": float, "unit": str,
#    "detail": str, "ok": bool, "error": str|None, "ts": iso,
#    "plan": str|None, "renewal_at": iso|None, "next_reset_at": iso|None,
#    "weekly_reset_at": iso|None, "primary_usage_percent": float|None,
#    "weekly_usage_percent": float|None, "limit_reached": bool}
from __future__ import annotations

import json
import math
import os
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter

router = APIRouter()

CACHE_TTL = 120  # seconds
_cache: dict[str, tuple[float, Any]] = {}


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (ValueError, OverflowError):
        return None


def _iso_date(value: Any) -> str | None:
    """Normalize ISO dates/times or Unix seconds/milliseconds to JSON-safe UTC.

    Preserve date-only values so clients do not shift a renewal to another day.
    Naive timestamps are treated as UTC; invalid/missing dates stay null.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, date):
            return value.isoformat()
        elif (number := _number(value)) is not None:
            parsed = datetime.fromtimestamp(number / 1000 if abs(number) >= 1e11 else number, timezone.utc)
        elif isinstance(value, str) and value.strip():
            value = value.strip()
            if len(value) == 10:
                return date.fromisoformat(value).isoformat()
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        else:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _reset(window: dict, observed_at: float | None = None) -> str | None:
    for field in ("resets_at", "reset_at", "resetsAt", "resetAt"):
        raw = window.get(field)
        numeric = _number(raw)
        # Some APIs use 0 to mean that no reset is scheduled.
        if numeric is not None and numeric <= 0:
            continue
        normalized = _iso_date(raw)
        if normalized is not None:
            return normalized
    seconds = _number(window.get("reset_after_seconds"))
    base = time.time() if observed_at is None else observed_at
    return _iso_date(base + seconds) if seconds is not None and seconds > 0 else None


def _plan(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("name")  # Never stringify subscription/auth objects.
    return value.strip()[:100] if isinstance(value, str) and value.strip() else None


def _safe_error(error: Exception) -> str:
    if isinstance(error, urllib.error.HTTPError):
        return f"provider request failed (HTTP {error.code})"
    if isinstance(error, TimeoutError):
        return "provider request timed out"
    return "provider data unavailable"


def _hermes_home() -> Path:
    """Active Hermes home. Prefers the runtime's own resolver so the plugin works
    under named profiles and remote/gateway processes alike."""
    try:
        from hermes_constants import get_hermes_home  # type: ignore
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes")))


HERMES_HOME = _hermes_home()
DEFAULT_HOME = Path.home() / ".hermes"
# Credential files may live in the profile home, the default home, or both.
_HOMES: tuple[Path, ...] = tuple(dict.fromkeys(
    (HERMES_HOME, Path(os.environ.get("HERMES_PROFILE_HOME", HERMES_HOME)), DEFAULT_HOME)))


def _load_env() -> dict[str, str]:
    """Read KEY=VALUE pairs from every candidate .env (first write wins)."""
    env: dict[str, str] = {}
    for home in _HOMES:
        path = home / ".env"
        try:
            for line in path.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
        except OSError:
            continue
    return env


_ENV = _load_env()


def _key(*names: str) -> str | None:
    for n in names:
        v = _ENV.get(n) or os.environ.get(n)
        if v:
            return v
    return None


def _auth_json() -> dict:
    """Merged auth.json view across candidate homes (profile first)."""
    merged: dict[str, Any] = {}
    for home in _HOMES:
        try:
            data = json.loads((home / "auth.json").read_text())
        except (OSError, json.JSONDecodeError):
            continue
        for section in ("providers", "credential_pool"):
            src = data.get(section) or {}
            dst = merged.setdefault(section, {})
            for k, v in src.items():
                if v:  # non-empty profile entry wins
                    dst.setdefault(k, v)
    return merged


def _get(url: str, headers: dict[str, str], timeout: float = 10.0) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "hermes-balance/1.0", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def _cached(key: str, fn):
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < CACHE_TTL:
        return hit[1]
    try:
        val = fn()
    except Exception as e:  # noqa: BLE001 - never expose exception payloads
        val = {"ok": False, "error": _safe_error(e)}
    _cache[key] = (now, val)
    return val


def _result(pid: str, label: str, kind: str, value, unit: str, detail: str = "", error: str | None = None,
            *, plan=None, renewal_at=None, next_reset_at=None, weekly_reset_at=None,
            primary_usage_percent=None, weekly_usage_percent=None, limit_reached=False) -> dict:
    return {
        "id": pid, "label": label, "kind": kind,
        "value": _number(value), "unit": unit, "detail": detail,
        "ok": error is None, "error": error, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "plan": _plan(plan), "renewal_at": _iso_date(renewal_at),
        "next_reset_at": _iso_date(next_reset_at), "weekly_reset_at": _iso_date(weekly_reset_at),
        "primary_usage_percent": _number(primary_usage_percent),
        "weekly_usage_percent": _number(weekly_usage_percent),
        "limit_reached": limit_reached is True,
    }


# ---------------------------------------------------------------- adapters --

def deepseek() -> dict:
    key = _key("DEEPSEEK_API_KEY")
    if not key:
        return _result("deepseek", "DeepSeek", "balance", None, "USD", error="no API key")
    d = _cached("deepseek", lambda: _get(
        "https://api.deepseek.com/user/balance",
        {"Authorization": f"Bearer {key}"}))
    if not isinstance(d, dict) or not isinstance(d.get("balance_infos"), list) or not d["balance_infos"]:
        return _result("deepseek", "DeepSeek", "balance", None, "USD", error="provider data unavailable")
    bal = _dict(d["balance_infos"][0])
    return _result("deepseek", "DeepSeek", "balance",
                   _number(bal.get("total_balance")), bal.get("currency") if bal.get("currency") in ("USD", "CNY") else "USD",
                   f"avail {_number(bal.get('granted_balance'))}, pending {_number(bal.get('topped_up_balance'))}")


def openrouter() -> dict:
    key = _key("OPENROUTER_API_KEY")
    if not key:
        return _result("openrouter", "OpenRouter", "balance", None, "USD", error="no API key")
    d = _cached("openrouter", lambda: _get(
        "https://openrouter.ai/api/v1/key",
        {"Authorization": f"Bearer {key}"}))
    if not isinstance(d, dict) or not isinstance(d.get("data"), dict):
        return _result("openrouter", "OpenRouter", "balance", None, "USD", error="provider data unavailable")
    data = d["data"]
    limit = _number(data.get("limit"))
    used = _number(data.get("usage")) or 0.0
    remaining = (limit - used) if limit is not None else None
    return _result("openrouter", "OpenRouter", "balance",
                   remaining, "USD", f"used ${used:.2f}" + (f" / ${limit:.2f}" if limit else " (unlimited)"))


def nous() -> dict:
    """Nous Portal credits via GET {portal}/api/oauth/account (verified live)."""
    def _entry() -> dict:
        auth = _auth_json()
        direct = (auth.get("providers", {}).get("nous") or {})
        if direct.get("access_token"):
            return direct
        for item in auth.get("credential_pool", {}).get("nous", []) or []:
            if isinstance(item, dict) and item.get("access_token"):
                return item
        return {}

    ent = _entry()
    tok = ent.get("access_token")
    if not tok:
        return _result("nous", "Nous Portal", "balance", None, "credits", error="no OAuth token")
    base = (ent.get("portal_base_url") or "https://portal.nousresearch.com").rstrip("/")
    d = _cached("nous", lambda: _get(f"{base}/api/oauth/account",
                                     {"Authorization": f"Bearer {tok}"}))
    if not isinstance(d, dict) or "paid_service_access" not in d:
        return _result("nous", "Nous Portal", "balance", None, "credits", error="provider data unavailable")
    paid = _dict(d.get("paid_service_access"))
    sub = _dict(d.get("subscription"))
    total = _number(paid.get("total_usable_credits"))
    if total is None:
        return _result("nous", "Nous Portal", "balance", None, "credits", error="provider data unavailable")
    detail = f"plan {_plan(sub.get('plan')) or '?'}, renews {(_iso_date(sub.get('current_period_end')) or '?')[:10]}"
    return _result("nous", "Nous Portal", "balance", round(total, 2), "USD", detail,
                   plan=sub.get("plan"), renewal_at=sub.get("current_period_end"))


def claude() -> dict:
    """Claude subscription usage via GET api.anthropic.com/api/oauth/usage.

    Token comes from Claude Code's ~/.claude/.credentials.json; Claude Code
    refreshes it on use, so an expired token means 'run claude once'.
    """
    token = _key("CLAUDE_CODE_OAUTH_TOKEN")
    tok_path = Path.home() / ".claude" / ".credentials.json"
    expires_at = None
    plan = None
    if not token:
        try:
            auth = json.loads(tok_path.read_text())
            oauth = _dict(_dict(auth).get("claudeAiOauth"))
            plan = _plan(oauth.get("subscriptionType"))
            token = oauth.get("accessToken")
            expires_at = oauth.get("expiresAt")  # unix ms
        except (OSError, AttributeError, json.JSONDecodeError):
            pass
    if not token:
        return _result("claude", "Claude", "usage", None, "%", error="no OAuth token")
    if isinstance(expires_at, (int, float)) and expires_at < time.time() * 1000:
        return _result("claude", "Claude", "usage", None, "%",
                       error="token expired — run `claude` once to refresh", plan=plan)

    def _fetch():
        req = urllib.request.Request(
            "https://api.anthropic.com/api/oauth/usage",
            headers={"Authorization": f"Bearer {token}",
                     "anthropic-beta": "oauth-2025-04-20"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode())

    d = _cached("claude", _fetch)
    if not isinstance(d, dict) or not any(k in d for k in ("five_hour", "seven_day")):
        return _result("claude", "Claude", "usage", None, "%", error="provider data unavailable", plan=plan)
    five = _dict(d.get("five_hour"))
    week = _dict(d.get("seven_day"))
    util = _number(five.get("utilization"))
    weekly_util = _number(week.get("utilization"))
    # OAuth usage returns percentages (unlike the fractional rate-limit headers).
    pct = round(util, 1) if util is not None else None
    weekly_pct = round(weekly_util, 1) if weekly_util is not None else None
    detail = f"5h {pct}%" + (f", weekly {weekly_pct}%" if week else "")
    sub = _dict(d.get("subscription"))
    return _result("claude", "Claude", "usage", pct, "%", detail,
                   plan=d.get("plan_type") or d.get("plan") or sub.get("plan") or plan,
                   renewal_at=sub.get("current_period_end"),
                   next_reset_at=_reset(five), weekly_reset_at=_reset(week),
                   primary_usage_percent=pct, weekly_usage_percent=weekly_pct)


def codex() -> dict:
    """OpenAI Codex / ChatGPT subscription usage from ~/.codex/auth.json."""
    tok_path = Path.home() / ".codex" / "auth.json"
    try:
        auth = json.loads(tok_path.read_text())
        token = auth.get("tokens", {}).get("access_token")
        account_id = auth.get("tokens", {}).get("account_id")
    except (OSError, json.JSONDecodeError):
        return _result("codex", "Codex", "usage", None, "%", error="no ~/.codex/auth.json")
    if not token:
        return _result("codex", "Codex", "usage", None, "%", error="no access token")

    def _fetch():
        req = urllib.request.Request(
            "https://chatgpt.com/backend-api/wham/usage",
            headers={"Authorization": f"Bearer {token}",
                     "chatgpt-account-id": account_id or ""})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode())

    d = _cached("codex", _fetch)
    if not isinstance(d, dict) or "rate_limit" not in d:
        return _result("codex", "Codex", "usage", None, "%", error="provider data unavailable")
    rl = _dict(d.get("rate_limit"))
    five = _dict(rl.get("primary_window"))
    week = _dict(rl.get("secondary_window"))
    pct, weekly_pct = _number(five.get("used_percent")), _number(week.get("used_percent"))
    observed_at = _cache.get("codex", (time.time(), None))[0]
    detail = f"5h {pct}%, weekly {weekly_pct}%, plan {_plan(d.get('plan_type')) or '?'}"
    return _result("codex", "Codex", "usage", pct, "%", detail,
                   plan=d.get("plan_type"), renewal_at=_dict(d.get("subscription")).get("current_period_end"),
                   next_reset_at=_reset(five, observed_at), weekly_reset_at=_reset(week, observed_at),
                   primary_usage_percent=pct, weekly_usage_percent=weekly_pct,
                   limit_reached=rl.get("limit_reached"))


def opencode() -> dict:
    """OpenCode Zen Go usage windows (no public balance API yet)."""
    key = _key("OPENCODE_API_KEY", "OPENCODE_ZEN_API_KEY", "OPENCODE_GO_API_KEY")
    if not key:
        # OpenCode stores keys in ~/.local/share/opencode/auth.json
        try:
            auth = json.loads((Path.home() / ".local/share/opencode/auth.json").read_text())
            key = (auth.get("opencode-go", {}) or {}).get("key") \
                or (auth.get("opencode", {}) or {}).get("key")
        except (OSError, json.JSONDecodeError):
            pass
    if not key:
        return _result("opencode", "OpenCode", "usage", None, "%", error="no API key")
    d = _cached("opencode", lambda: _get(
        "https://opencode.ai/zen/go/v1/usage",
        {"Authorization": f"Bearer {key}"}))
    usage = _dict(_dict(d).get("usage"))
    rolling = _dict(usage.get("rolling"))
    if not usage:
        return _result("opencode", "OpenCode", "usage", None, "%", error="provider data unavailable")
    weekly = _dict(usage.get("weekly"))
    monthly = _dict(usage.get("monthly"))
    pct = _number(rolling.get("percent"))
    detail = f"5h {pct}%, weekly {_number(weekly.get('percent'))}%"
    if monthly.get("status") == "rate-limited":
        detail += f" (monthly {_number(monthly.get('percent'))}% — limited)"
    return _result("opencode", "OpenCode", "usage", pct, "%", detail,
                   plan=d.get("plan") or _dict(d.get("subscription")).get("plan"),
                   renewal_at=_dict(d.get("subscription")).get("current_period_end"),
                   next_reset_at=_reset(rolling), weekly_reset_at=_reset(weekly),
                   primary_usage_percent=pct, weekly_usage_percent=weekly.get("percent"),
                   limit_reached=any(w.get("status") == "rate-limited" for w in (rolling, weekly, monthly)))


def commandcode() -> dict:
    """Command Code credits via GET https://api.commandcode.ai/alpha/billing/credits."""
    tok_path = Path.home() / ".commandcode" / "auth.json"
    try:
        auth = json.loads(tok_path.read_text())
    except (OSError, json.JSONDecodeError):
        return _result("commandcode", "CommandCode", "balance", None, "credits",
                       error="no ~/.commandcode/auth.json")
    token = auth.get("apiKey") or (auth.get("tokens", {}) or {}).get("access_token")
    if not token:
        return _result("commandcode", "CommandCode", "balance", None, "credits",
                       error="no apiKey in auth.json")

    def _fetch():
        req = urllib.request.Request(
            "https://api.commandcode.ai/alpha/billing/credits",
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json",
                     "User-Agent": "cli",
                     "x-command-code-version": "1.53.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode())

    d = _cached("commandcode", _fetch)
    credits = _dict(_dict(d).get("credits"))
    if not credits:
        return _result("commandcode", "CommandCode", "balance", None, "credits", error="provider data unavailable")
    total = sum(_number(credits.get(field)) or 0 for field in ("monthlyCredits", "purchasedCredits", "freeCredits"))
    wl = _dict(d.get("windowLimits"))
    five = _dict(wl.get("fiveHour"))
    weekly = _dict(wl.get("weekly"))

    def percent(window):
        used, cap = _number(window.get("used")), _number(window.get("cap"))
        return used / cap * 100 if used is not None and cap is not None and cap > 0 else None

    detail = f"5h {_number(five.get('used'))}/{_number(five.get('cap'))} credits, weekly cap {_number(weekly.get('cap'))} credits"
    return _result("commandcode", "CommandCode", "balance", round(total, 2), "credits", detail,
                   plan=d.get("plan") or _dict(d.get("subscription")).get("plan"),
                   renewal_at=_dict(d.get("subscription")).get("current_period_end"),
                   next_reset_at=_reset(five), weekly_reset_at=_reset(weekly),
                   primary_usage_percent=percent(five), weekly_usage_percent=percent(weekly),
                   limit_reached=wl.get("limited") is True or five.get("exceeded") is True or weekly.get("exceeded") is True)


ADAPTERS = {
    "nous": nous,
    "claude": claude,
    "codex": codex,
    "openrouter": openrouter,
    "opencode": opencode,
    "commandcode": commandcode,
    "deepseek": deepseek,
}

ORDER = ["nous", "claude", "codex", "opencode", "commandcode", "openrouter", "deepseek"]


@router.get("/summary")
def summary() -> dict:
    providers = []
    for pid in ORDER:
        try:
            providers.append(ADAPTERS[pid]())
        except Exception as e:  # noqa: BLE001
            providers.append(_result(pid, pid, "balance", None, "", error=_safe_error(e)))
    # Combined headline: sum of remaining balances (monetary-ish units),
    # plus count of providers in trouble.
    bal = sum(p["value"] for p in providers
              if p["kind"] == "balance" and p["ok"] and isinstance(p["value"], (int, float)))
    return {"providers": providers, "combined_balance": round(bal, 2), "ts": time.time()}


@router.post("/refresh")
def refresh() -> dict:
    _cache.clear()
    return summary()


@router.get("/{provider_id}")
def one(provider_id: str) -> dict:
    if provider_id not in ADAPTERS:
        return {"error": f"unknown provider {provider_id!r}"}
    return ADAPTERS[provider_id]()
