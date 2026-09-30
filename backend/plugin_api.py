# plugin_api.py — backend for the provider-balance desktop plugin.
# Mounted by the gateway at /api/plugins/provider-balance/*.
# Reads provider credentials from local Hermes env/auth files at request
# time; never logs secrets.
#
# Provider adapters return a normalised dict:
#   {"id", "label", "kind": "balance"|"usage", "value": float, "unit": str,
#    "detail": str, "ok": bool, "error": str|None, "ts": iso,
#    "plan": str|None, "renewal_at": iso|None, "next_reset_at": iso|None,
#    "weekly_reset_at": iso|None, "monthly_reset_at": iso|None,
#    "primary_usage_percent": float|None, "weekly_usage_percent": float|None,
#    "monthly_usage_percent": float|None, "limit_reached": bool, "unlimited": bool}
#
# Window vocabulary: primary = shortest rolling window (5h), weekly, monthly.
# A provider leaves a window null when it has no such concept. One exception:
# CommandCode publishes no monthly cap, so its monthly gauge is derived from two
# published period figures — see commandcode().
from __future__ import annotations

import json
import importlib.util
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request

router = APIRouter()

# Must match the plugin folder name used by the dashboard route mount.
PLUGIN_PREFIX = "/api/plugins/provider-balance"
_RELOAD_LOCK = threading.Lock()


def _is_plugin_route(route: Any) -> bool:
    """True only for this plugin's own routes — anchored, so a sibling plugin whose
    name merely starts with ours cannot be deleted by a reload."""
    path = str(getattr(route, "path", ""))
    return path == PLUGIN_PREFIX or path.startswith(PLUGIN_PREFIX + "/")

CACHE_TTL = 120  # seconds
PAYG_PROBE_CACHE_TTL = 15 * 60  # keep the billable Z.ai funding check infrequent
# Z.ai states plan-absence itself (the quota route answers "no coding plan" for a
# pay-as-you-go account), so the adapter can publish it as a fact. Providers whose
# payload carries no plan field at all stay silent rather than claiming this.
ZAI_NO_PLAN = "No coding plan (PAYG only)"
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


def _text(value: Any) -> str:
    """Compact display number for detail strings: '?' when absent, no float noise."""
    number = _number(value)
    if number is None:
        return "?"
    return f"{number:.2f}".rstrip("0").rstrip(".") or "0"


def _now() -> datetime:
    """Current UTC time; wrapped so tests can pin it."""
    return datetime.now(timezone.utc)


def _future(iso: Any) -> bool:
    """True when an ISO UTC instant is still ahead of now.

    Dates a period-scoped figure: once a period has ended, the provider's own numbers
    may already belong to different periods, so the figure must not be published.
    Date-only values are accepted (``_iso_date`` preserves them) and read as midnight UTC.
    """
    if not isinstance(iso, str) or not iso:
        return False
    try:
        parsed = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed > _now()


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
    if isinstance(error, urllib.error.URLError):
        return "provider unreachable"
    return "provider data unavailable"


# Every reason this module is allowed to publish. Anything else — a provider payload that
# happens to carry its own `error` key, for instance — is replaced by the generic message,
# so foreign text can never reach the client through us.
_SAFE_REASONS = (
    "provider request timed out",
    "provider unreachable",
    "provider data unavailable",
    "no OAuth token",
    "no access token",
    "no API key",
    "no apiKey in auth.json",
    "no ~/.codex/auth.json",
    "no ~/.commandcode/auth.json",
    "token expired — run `claude` once to refresh",
    "no console session cookie",
    "console session expired - re-paste the cookie",
)
_SAFE_HTTP = re.compile("^provider request failed [(]HTTP [0-9][0-9][0-9][)]$")


def _safe_reason(text: Any, fallback: str = "provider data unavailable") -> str:
    """Pass through only text this module authored; anything else falls back."""
    if isinstance(text, str) and (text in _SAFE_REASONS or _SAFE_HTTP.match(text)):
        return text
    return fallback


def _unavailable(cached: Any, fallback: str = "provider data unavailable") -> str:
    """Why a provider could not be read: a transport failure if there was one, else a
    shape problem.

    `_cached` stores {"ok": False, "error": <reason>} instead of raising, and the adapters
    used to discard it — so every 401, 403, 429 and timeout reached the card as the same
    generic message. The reason is passed through `_safe_reason`, which admits only
    vocabulary this module authors.
    """
    if isinstance(cached, dict) and cached.get("ok") is False:
        return _safe_reason(cached.get("error"), fallback)
    return fallback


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


def _env_paths() -> tuple[Path, ...]:
    """Candidate .env files, weakest home first so a specific home overrides."""
    return tuple(home / ".env" for home in reversed(_HOMES))


def _read_env(path: Path) -> dict[str, str]:
    pairs: dict[str, str] = {}
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return pairs
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        pairs[k.strip()] = v.strip().strip('"').strip("'")
    return pairs


def _env_state() -> tuple[tuple[str, int], ...]:
    """(path, mtime_ns) per candidate .env — the refresh trigger."""
    state = []
    for path in _env_paths():
        try:
            state.append((str(path), path.stat().st_mtime_ns))
        except OSError:
            state.append((str(path), 0))
    return tuple(state)


def _load_env() -> dict[str, str]:
    """Read KEY=VALUE pairs from every candidate .env (most specific home wins)."""
    env: dict[str, str] = {}
    for path in _env_paths():
        env.update(_read_env(path))
    return env


_ENV = _load_env()
_ENV_STATE = _env_state()


def _refresh_env() -> None:
    """Re-read the .env files when one changed on disk.

    A key rotated after the server started would otherwise stay invisible for the
    whole process lifetime — that is exactly how the card reported a 403 for an
    account whose newer key was already on disk.
    """
    global _ENV, _ENV_STATE
    state = _env_state()
    if state != _ENV_STATE:
        _ENV, _ENV_STATE = _load_env(), state


def _key(*names: str) -> str | None:
    _refresh_env()
    for n in names:
        v = _ENV.get(n) or os.environ.get(n)
        if v:
            return v
    return None


def _key_candidates(*names: str) -> list[str]:
    """Every configured value for these names, most specific home first.

    One credential can be refused while another is entitled (observed live: a
    global .env holding a 403 key and a profile .env holding the working one), and
    which file a server reads first depends on how it was started. The resolved
    key leads; the remaining homes and the process environment follow.
    """
    _refresh_env()
    found: list[str] = []
    primary = _key(*names)
    if primary:
        found.append(primary)
    for path in reversed(_env_paths()):  # most specific home first
        pairs = _read_env(path)
        for n in names:
            v = pairs.get(n)
            if v and v not in found:
                found.append(v)
    for n in names:
        v = os.environ.get(n)
        if v and v not in found:
            found.append(v)
    return found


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


def _post(url: str, headers: dict[str, str], body: dict, timeout: float = 10.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"User-Agent": "hermes-balance/1.0", "Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def _cached(key: str, fn, ttl: float = CACHE_TTL):
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    try:
        val = fn()
    except Exception as e:  # noqa: BLE001 - never expose exception payloads
        val = {"ok": False, "error": _safe_error(e)}
    _cache[key] = (now, val)
    return val


def _result(pid: str, label: str, kind: str, value, unit: str, detail: str = "", error: str | None = None,
            *, plan=None, renewal_at=None, next_reset_at=None, weekly_reset_at=None, monthly_reset_at=None,
            primary_usage_percent=None, weekly_usage_percent=None, monthly_usage_percent=None,
            limit_reached=False, unlimited=False) -> dict:
    return {
        "id": pid, "label": label, "kind": kind,
        "value": _number(value), "unit": unit, "detail": detail,
        "ok": error is None, "error": error, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "plan": _plan(plan), "renewal_at": _iso_date(renewal_at),
        "next_reset_at": _iso_date(next_reset_at), "weekly_reset_at": _iso_date(weekly_reset_at),
        "monthly_reset_at": _iso_date(monthly_reset_at),
        "primary_usage_percent": _number(primary_usage_percent),
        "weekly_usage_percent": _number(weekly_usage_percent),
        "monthly_usage_percent": _number(monthly_usage_percent),
        "limit_reached": limit_reached is True,
        # The provider answered and reports no ceiling at all (OpenRouter with no
        # per-key limit). Distinct from a failure, so the card must not call it one.
        "unlimited": unlimited is True,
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
        return _result("deepseek", "DeepSeek", "balance", None, "USD", error=_unavailable(d))
    bal = _dict(d["balance_infos"][0])
    return _result("deepseek", "DeepSeek", "balance",
                   _number(bal.get("total_balance")), bal.get("currency") if bal.get("currency") in ("USD", "CNY") else "USD",
                   f"avail {_text(bal.get('granted_balance'))}, pending {_text(bal.get('topped_up_balance'))}")


def zai() -> dict:
    key = _key("GLM_API_KEY", "ZAI_API_KEY", "ZHIPU_API_KEY")
    if not key:
        return _result("zai", "Z.ai / GLM", "balance", None, "USD", error="no API key")
    headers = {"Authorization": f"Bearer {key}"}
    quota = _cached("zai:quota", lambda: _get(
        "https://api.z.ai/api/monitor/usage/quota/limit", headers))
    if not isinstance(quota, dict):
        return _result("zai", "Z.ai / GLM", "balance", None, "USD", error="provider data unavailable")
    if quota.get("ok") is False:
        return _result("zai", "Z.ai / GLM", "balance", None, "USD", error=_unavailable(quota))

    # Z.ai encodes an absent Coding Plan as code 500 in an otherwise successful HTTP
    # response. This is a normal PAYG account state, so inspect the API envelope.
    no_plan = (_number(quota.get("code")) == 500 and quota.get("success") is False
               and "coding plan" in str(quota.get("msg") or "").lower())
    if no_plan:
        def probe():
            try:
                return _post("https://api.z.ai/api/paas/v4/chat/completions", headers, {
                    "model": "glm-5.3-flash", "messages": [{"role": "user", "content": "hi"}],
                    "max_tokens": 1})
            except urllib.error.HTTPError as error:
                # A depleted PAYG wallet is returned as an HTTP error. Read it only to
                # classify the documented code; no response text is ever published.
                try:
                    payload = json.loads(error.read().decode())
                except (UnicodeDecodeError, json.JSONDecodeError):
                    payload = {}
                return {"payload": payload, "error": _safe_error(error)}

        funded = _cached("zai:probe", probe, PAYG_PROBE_CACHE_TTL)
        if not isinstance(funded, dict):
            return _result("zai", "Z.ai / GLM", "balance", None, "USD", error="provider data unavailable")
        if funded.get("ok") is False:
            return _result("zai", "Z.ai / GLM", "balance", None, "USD", error=_unavailable(funded))
        payload = _dict(funded.get("payload")) or funded
        error = _dict(payload.get("error"))
        codes = (_number(payload.get("code")), _number(error.get("code")))
        messages = (payload.get("msg"), payload.get("message"), error.get("message"))
        if 1113 in codes or any(isinstance(message, str) and "insufficient balance" in message.lower()
                                for message in messages):
            return _result("zai", "Z.ai / GLM", "balance", 0.0, "USD", "PAYG balance empty",
                           plan=ZAI_NO_PLAN)
        if funded.get("error"):
            return _result("zai", "Z.ai / GLM", "balance", None, "USD",
                           error=_safe_reason(funded.get("error")))
        completed = (isinstance(payload.get("choices"), list) and bool(payload["choices"])) \
            or (isinstance(payload.get("id"), str) and bool(payload["id"].strip()))
        if not completed:
            return _result("zai", "Z.ai / GLM", "balance", None, "USD",
                           error="provider data unavailable")
        return _result("zai", "Z.ai / GLM", "balance", None, "USD",
                       "Funded (PAYG) - balance not exposed by API", plan=ZAI_NO_PLAN)

    data = _dict(quota.get("data"))
    limits = data.get("limits")
    if _number(quota.get("code")) != 200 or quota.get("success") is not True or not isinstance(limits, list):
        return _result("zai", "Z.ai / GLM", "balance", None, "USD", error="provider data unavailable")
    # Z.ai renamed the plan windows' type to CREDIT_LIMIT; TOKENS_LIMIT is the older spelling. A payload
    # that reports one unit under both types is ambiguous, so that window is published as absent rather
    # than as an order-dependent number.
    limits_by_unit: dict[Any, dict] = {}
    conflicted: set = set()
    for limit in limits:
        if not isinstance(limit, dict) or limit.get("type") not in ("TOKENS_LIMIT", "CREDIT_LIMIT"):
            continue
        unit = _number(limit.get("unit"))
        if unit in limits_by_unit:
            conflicted.add(unit)
        else:
            limits_by_unit[unit] = _dict(limit)
    for unit in conflicted:
        limits_by_unit.pop(unit, None)
    five = limits_by_unit.get(3.0, {})
    weekly = limits_by_unit.get(6.0, {})
    if not five and not weekly:
        return _result("zai", "Z.ai / GLM", "balance", None, "USD", error="provider data unavailable")
    return _result("zai", "Z.ai / GLM", "balance", None, "USD", "GLM Coding Plan quota",
                   plan="GLM Coding Plan", next_reset_at=five.get("nextResetTime"),
                   weekly_reset_at=weekly.get("nextResetTime"),
                   primary_usage_percent=five.get("percentage"), weekly_usage_percent=weekly.get("percentage"))


def openrouter() -> dict:
    key = _key("OPENROUTER_API_KEY")
    if not key:
        return _result("openrouter", "OpenRouter", "balance", None, "USD", error="no API key")
    headers = {"Authorization": f"Bearer {key}"}

    def fetch() -> dict:
        results = {}
        for name, url in (
            ("credits", "https://openrouter.ai/api/v1/credits"),
            ("key", "https://openrouter.ai/api/v1/key"),
        ):
            try:
                results[name] = {"ok": True, "data": _get(url, headers)}
            except Exception as error:  # noqa: BLE001 - retain each endpoint's safe failure
                results[name] = {"ok": False, "error": _safe_error(error)}
        return results

    cached = _cached("openrouter", fetch)
    if _dict(cached).get("ok") is False:
        return _result("openrouter", "OpenRouter", "balance", None, "USD", error=_unavailable(cached))
    credits = _dict(_dict(cached).get("credits"))
    key_result = _dict(_dict(cached).get("key"))
    credit_data = _dict(_dict(credits.get("data")).get("data"))
    key_data = _dict(_dict(key_result.get("data")).get("data"))
    total_credits = _number(credit_data.get("total_credits"))
    total_usage = _number(credit_data.get("total_usage"))
    has_credits = credits.get("ok") is True and total_credits is not None and total_usage is not None
    has_key = key_result.get("ok") is True and bool(key_data)

    if not has_credits and not has_key:
        return _result("openrouter", "OpenRouter", "balance", None, "USD",
                       error=_unavailable(credits if credits.get("ok") is False else key_result))

    windows = []
    for label, field in (("24h", "usage_daily"), ("7d", "usage_weekly"), ("30d", "usage_monthly")):
        value = _number(key_data.get(field))
        if value is not None:
            windows.append(f"{label} ${value:.2f}")

    if has_credits:
        detail = f"granted ${total_credits:.2f} / used ${total_usage:.2f}"
    else:
        key_used = _number(key_data.get("usage"))
        detail = "credit unavailable" + (f" - key spend ${key_used:.2f}" if key_used is not None else "")
    if windows:
        detail += " · key " + " · ".join(windows)

    key_limit = _number(key_data.get("limit"))
    key_remaining = _number(key_data.get("limit_remaining"))
    if key_limit is not None:
        if key_remaining is None:
            key_used = _number(key_data.get("usage"))
            key_remaining = key_limit - key_used if key_used is not None else None
        detail += f" · key limit ${key_limit:.2f}, " + (
            f"${key_remaining:.2f} left" if key_remaining is not None else "? left")

    # This flag describes only the key's optional spending ceiling. The wallet remains
    # the headline whenever credits answered, including when it is empty or overdrawn.
    wallet = total_credits - total_usage if has_credits else None
    unlimited = has_credits and has_key and key_data.get("limit") is None
    limit_reached = wallet is not None and wallet > 0 and key_remaining is not None and key_remaining <= 0
    return _result("openrouter", "OpenRouter", "balance",
                   wallet, "USD", detail, limit_reached=limit_reached, unlimited=unlimited)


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
        return _result("nous", "Nous Portal", "balance", None, "credits", error=_unavailable(d))
    paid = _dict(d.get("paid_service_access"))
    sub = _dict(d.get("subscription"))
    total = _number(paid.get("total_usable_credits"))
    if total is None:
        return _result("nous", "Nous Portal", "balance", None, "credits", error=_unavailable(d))
    detail = f"plan {_plan(sub.get('plan')) or '?'}, renews {(_iso_date(sub.get('current_period_end')) or '?')[:10]}"
    # Monthly allowance gauge: credits granted for the period versus what is left.
    # The clamp hides one ambiguity on purpose — rollover or purchased credits can
    # leave more than the grant, which reads as 0% rather than a negative use.
    granted, left = _number(sub.get("monthly_credits")), _number(sub.get("credits_remaining"))
    monthly_pct = None
    if granted is not None and granted > 0 and left is not None:
        monthly_pct = round(max(0.0, min(1.0, (granted - left) / granted)) * 100, 1)
    return _result("nous", "Nous Portal", "balance", round(total, 2), "USD", detail,
                   plan=sub.get("plan"), renewal_at=sub.get("current_period_end"),
                   monthly_reset_at=sub.get("current_period_end"),
                   monthly_usage_percent=monthly_pct)


CLAUDE_KEYCHAIN_SERVICE = "Claude Code-credentials"


def _keychain_claude_entry() -> dict:
    """The macOS login-keychain copy of Claude Code's credentials, or {}.

    `security -w` prints only the item payload. stdin is closed so the call cannot fall
    back to reading a terminal, and the timeout bounds a keychain that wants interaction;
    a keychain that refuses simply yields no entry.
    """
    try:
        found = subprocess.run(["security", "find-generic-password", "-s", CLAUDE_KEYCHAIN_SERVICE, "-w"],
                               capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
        if found.returncode != 0 or not found.stdout.strip():
            return {}
        return _dict(_dict(json.loads(found.stdout)).get("claudeAiOauth"))
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def _claude_credentials() -> tuple[str | None, float | None, str | None]:
    """Claude Code's OAuth blob as (token, expiresAt in ms, subscription type).

    The credentials file is read first, and the login keychain only when the file cannot
    serve: the CLI rewrites the file rarely, so the keychain can hold a token hours newer
    than the file (verified live — file expired 12:53, keychain valid to 23:30), but
    shelling out on every request would add latency and could raise a keychain prompt.

    Freshness order: a token whose stated expiry is still ahead beats one that states no
    expiry, which beats a known-expired one — an absent expiry is unknown, not expired.
    Nothing beyond the token itself leaves this function.
    """
    now_ms = time.time() * 1000
    file_entry: dict = {}
    try:
        file_entry = _dict(_dict(json.loads(
            (Path.home() / ".claude" / ".credentials.json").read_text())).get("claudeAiOauth"))
    except (OSError, ValueError):
        pass
    file_expiry = _number(file_entry.get("expiresAt"))
    if file_entry.get("accessToken") and (file_expiry is None or file_expiry > now_ms):
        return file_entry["accessToken"], file_expiry, _plan(file_entry.get("subscriptionType"))

    live, unknown, expired = [], [], []
    for entry in (_keychain_claude_entry(), file_entry):
        if not entry.get("accessToken"):
            continue
        expiry = _number(entry.get("expiresAt"))
        if expiry is None:
            unknown.append(entry)
        elif expiry > now_ms:
            live.append(entry)
        else:
            expired.append(entry)
    pool = live or unknown or expired
    if not pool:
        return None, None, None
    best = max(pool, key=lambda entry: _number(entry.get("expiresAt")) or 0.0)
    return best["accessToken"], _number(best.get("expiresAt")), _plan(best.get("subscriptionType"))


def claude() -> dict:
    """Claude subscription usage via GET api.anthropic.com/api/oauth/usage.

    Credentials and the request are resolved inside the cached step, so a cache hit
    touches neither the credentials file nor the keychain. Token: CLAUDE_CODE_OAUTH_TOKEN,
    else Claude Code's own store (file first, then the macOS keychain). Expiry is never
    judged pre-emptively from a file: the API's own 401 is the authoritative signal.
    """
    override = _key("CLAUDE_CODE_OAUTH_TOKEN")

    def sample() -> dict:
        token, plan = override, None
        if not token:
            token, _expires_at, plan = _claude_credentials()
        if not token:
            return {"ok": False, "error": "no OAuth token", "plan": None}
        try:
            payload = _get("https://api.anthropic.com/api/oauth/usage",
                           {"Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20"})
        except Exception as e:  # noqa: BLE001 - sanitised here, never the payload
            error = _safe_error(e)
            # An expired or revoked token answers 401 — verified live for both an expired
            # and a garbage token. A 403 is an entitlement answer, so it keeps its reason.
            if isinstance(e, urllib.error.HTTPError) and e.code == 401:
                error = "token expired — run `claude` once to refresh"
            return {"ok": False, "error": error, "plan": plan}
        return {"ok": True, "error": None, "plan": plan, "data": payload}

    outcome = _dict(_cached("claude", sample))
    plan = outcome.get("plan")
    if outcome.get("ok") is not True:
        return _result("claude", "Claude", "usage", None, "%",
                       error=_safe_reason(outcome.get("error")), plan=plan)
    d = _dict(outcome.get("data"))
    if not any(k in d for k in ("five_hour", "seven_day")):
        return _result("claude", "Claude", "usage", None, "%",
                       error="provider data unavailable", plan=plan)
    five = _dict(d.get("five_hour"))
    week = _dict(d.get("seven_day"))
    util = _number(five.get("utilization"))
    weekly_util = _number(week.get("utilization"))
    # OAuth usage returns percentages (unlike the fractional rate-limit headers).
    pct = round(util, 1) if util is not None else None
    weekly_pct = round(weekly_util, 1) if weekly_util is not None else None
    detail = f"5h {_text(util)}%" + (f", weekly {_text(weekly_util)}%" if week else "")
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
        return _result("codex", "Codex", "usage", None, "%", error=_unavailable(d))
    rl = _dict(d.get("rate_limit"))
    five = _dict(rl.get("primary_window"))
    week = _dict(rl.get("secondary_window"))
    pct, weekly_pct = _number(five.get("used_percent")), _number(week.get("used_percent"))
    observed_at = _cache.get("codex", (time.time(), None))[0]
    detail = f"5h {_text(five.get('used_percent'))}%, weekly {_text(week.get('used_percent'))}%, plan {_plan(d.get('plan_type')) or '?'}"
    return _result("codex", "Codex", "usage", pct, "%", detail,
                   plan=d.get("plan_type"), renewal_at=_dict(d.get("subscription")).get("current_period_end"),
                   next_reset_at=_reset(five, observed_at), weekly_reset_at=_reset(week, observed_at),
                   primary_usage_percent=pct, weekly_usage_percent=weekly_pct,
                   limit_reached=rl.get("limit_reached"))


def opencode() -> dict:
    """OpenCode Zen Go usage windows (no public balance API yet)."""
    keys = _key_candidates("OPENCODE_API_KEY", "OPENCODE_ZEN_API_KEY", "OPENCODE_GO_API_KEY")
    if not keys:
        # OpenCode stores keys in ~/.local/share/opencode/auth.json
        try:
            auth = json.loads((Path.home() / ".local/share/opencode/auth.json").read_text())
            for section in ("opencode-go", "opencode"):
                candidate = (auth.get(section, {}) or {}).get("key")
                if candidate:
                    keys.append(candidate)
        except (OSError, json.JSONDecodeError):
            pass
    if not keys:
        return _result("opencode", "OpenCode", "usage", None, "%", error="no API key")

    def sample() -> dict:
        """Try each stored key until one is entitled.

        A 401/403 refuses that credential, not the account: a dead key in one home
        must not hide a working key in another (this is exactly the live case that
        reported 403 for a subscribed account). Every other failure is final.
        """
        last_error = "provider data unavailable"
        for key in keys:
            try:
                return {"ok": True, "payload": _get(
                    "https://opencode.ai/zen/go/v1/usage",
                    {"Authorization": f"Bearer {key}"})}
            except urllib.error.HTTPError as error:
                last_error = _safe_error(error)
                if error.code not in (401, 403):
                    break
            except Exception as error:  # noqa: BLE001 - sanitised, never the payload
                last_error = _safe_error(error)
                break
        return {"ok": False, "error": last_error}

    outcome = _dict(_cached("opencode", sample))
    if outcome.get("ok") is not True:
        return _result("opencode", "OpenCode", "usage", None, "%",
                       error=_safe_reason(outcome.get("error")))
    d = _dict(outcome.get("payload"))
    usage = _dict(_dict(d).get("usage"))
    rolling = _dict(usage.get("rolling"))
    if not usage:
        return _result("opencode", "OpenCode", "usage", None, "%", error="provider data unavailable")
    weekly = _dict(usage.get("weekly"))
    monthly = _dict(usage.get("monthly"))
    pct = _number(rolling.get("percent"))
    detail = f"5h {_text(pct)}%, weekly {_text(weekly.get('percent'))}%"
    if monthly.get("status") == "rate-limited":
        detail += f" (monthly {_text(monthly.get('percent'))}% — limited)"
    return _result("opencode", "OpenCode", "usage", pct, "%", detail,
                   plan=d.get("plan") or _dict(d.get("subscription")).get("plan"),
                   renewal_at=_dict(d.get("subscription")).get("current_period_end"),
                   next_reset_at=_reset(rolling), weekly_reset_at=_reset(weekly), monthly_reset_at=_reset(monthly),
                   primary_usage_percent=pct, weekly_usage_percent=weekly.get("percent"),
                   monthly_usage_percent=monthly.get("percent"),
                   limit_reached=any(w.get("status") == "rate-limited" for w in (rolling, weekly, monthly)))


def commandcode() -> dict:
    """Command Code credits via GET /alpha/billing/credits, plus its monthly billing
    period (GET /alpha/billing/subscriptions) and period consumption
    (GET /alpha/usage/summary).

    All three routes are sampled under ONE cache entry: the monthly gauge mixes
    numbers from two of them, and separate TTLs could pair a fresh grant with the
    previous period's consumption across a rollover. Each fetch fails independently
    so a decoration route can never blank the balance row.
    """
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

    headers = {"Authorization": f"Bearer {token}",
               "Content-Type": "application/json",
               "User-Agent": "cli",
               "x-command-code-version": "1.53.0"}

    def sample() -> dict:
        """One instant, three routes; each failure is local to its own key."""
        out: dict[str, Any] = {}
        for name, path in (("credits", "billing/credits"),
                           ("subscription", "billing/subscriptions"),
                           ("usage", "usage/summary")):
            try:
                out[name] = _get(f"https://api.commandcode.ai/alpha/{path}", headers)
            except Exception as e:  # noqa: BLE001 - never echo an exception payload
                out[name] = {"ok": False, "error": _safe_error(e)}
        return out

    d = _dict(_cached("commandcode", sample))
    balance_payload = _dict(d.get("credits"))
    credits = _dict(balance_payload.get("credits"))
    if not credits:
        # Prefer the credits route's own failure; fall back to a bundle-level one.
        return _result("commandcode", "CommandCode", "balance", None, "credits",
                       error=_unavailable(balance_payload, _unavailable(d)))
    total = sum(_number(credits.get(field)) or 0 for field in ("monthlyCredits", "purchasedCredits", "freeCredits"))
    wl = _dict(balance_payload.get("windowLimits"))
    five = _dict(wl.get("fiveHour"))
    weekly = _dict(wl.get("weekly"))
    subscription = _dict(_dict(d.get("subscription")).get("data"))
    summary = _dict(d.get("usage"))
    period_end = _iso_date(subscription.get("currentPeriodEnd"))

    def percent(window):
        used, cap = _number(window.get("used")), _number(window.get("cap"))
        return used / cap * 100 if used is not None and cap is not None and cap > 0 else None

    def hit(window):
        # Non-boolean encodings ("true", 1) are deliberately ignored: the provider
        # returns real JSON booleans, and `limit_reached is True` downstream would
        # drop a truthy non-bool anyway.
        if window.get("exceeded") is True:
            return True
        # `limited` only corroborates: a fully consumed window is a hit even when
        # the provider never sets `exceeded`, but `limited` alone is not one.
        return wl.get("limited") is True and (percent(window) or 0) >= 100

    detail = (f"5h {_text(five.get('used'))}/{_text(five.get('cap'))} credits, "
              f"weekly cap {_text(weekly.get('cap'))} credits")
    # The API publishes no monthly cap, so the billing period's grant is derived from
    # the two numbers it does report for that period: monthly credits still remaining
    # plus monthly credits already consumed. Guards: the summary must be scoped to the
    # billing period (a lifetime figure is never a monthly one), the period end must be
    # a real date that is still ahead of now (a period that has ended, or a rollover
    # caught mid-sampling, can pair numbers from two different periods), so a
    # percentage never travels without a live month. Assumes the monthly bucket is what
    # those requests consumed; top-ups live in purchasedCredits and are outside this
    # gauge. The two divisors are sampled under one cache entry for the same reason.
    basis = str(summary.get("periodBasis") or "").strip().lower()
    consumed = _number(summary.get("totalMonthlyCredits")) if basis == "billing-period" else None
    remaining = _number(credits.get("monthlyCredits"))
    monthly_pct = None
    if _future(period_end) and consumed is not None and remaining is not None and consumed + remaining > 0:
        # Clamped like the Nous gauge: a negative remaining (overage) can leave the
        # ratio above 100, and a percentage is a display bound, not an open number.
        monthly_pct = round(max(0.0, min(100.0, consumed / (consumed + remaining) * 100)), 1)
    # `windowLimits.limited` reports that the account HAS window limits, not that
    # they were hit (verified live: limited=True at 0.07% usage, exceeded=False on
    # both windows). Only a hit sets limit_reached: a per-window `exceeded`, or a
    # fully consumed window while `limited` is set. The top-level
    # `windowLimits.exceeded` is present-but-null on the live account, so it is
    # honoured only if a provider ever sets it true.
    # The subscriptions route is the plan's only source: the credits payload carries
    # no plan field (verified live). planId is "individual-goat" on a Go/GOAT account.
    plan = subscription.get("planId")
    plan = plan.strip() if isinstance(plan, str) and plan.strip() else None
    # `_text()` is a number formatter and would render the id as "?"; the raw string
    # passes through verbatim, never derived or prettified.
    detail += f", plan {plan}" if plan else ""
    return _result("commandcode", "CommandCode", "balance", round(total, 2), "credits", detail,
                   plan=plan,
                   renewal_at=period_end or _dict(balance_payload.get("subscription")).get("current_period_end"),
                   next_reset_at=_reset(five), weekly_reset_at=_reset(weekly), monthly_reset_at=period_end,
                   primary_usage_percent=percent(five), weekly_usage_percent=percent(weekly),
                   monthly_usage_percent=monthly_pct,
                   limit_reached=wl.get("exceeded") is True or hit(five) or hit(weekly))


ILMU_BASE = "https://console.ilmu.ai"
ILMU_COOKIE_NAME = "ilmu_session"


def _tokens(value: Any) -> str:
    """Compact display form for token counts: '?' when absent, M/k units otherwise.

    ILMU grants run to tens of millions of tokens, so a raw figure would dominate
    the detail line; one decimal is enough at that scale, and a whole ".0" beside
    it is noise (50M, not 50.0M).
    """
    number = _number(value)
    if number is None:
        return "?"
    if number >= 1e6:
        return f"{number / 1e6:.1f}".removesuffix(".0") + "M"
    if number >= 1e3:
        return f"{number / 1e3:.0f}k"
    return f"{number:.0f}"


def ilmu() -> dict:
    """ILMU (YTL AI Labs) plan tokens via the Console API (verified live).

    The console speaks session cookie, not API key: every route answers 401 for a
    bare `sk-` key, so the pasted `ilmu_session` value is the only usable
    credential. The row's headline is the PAYG wallet (MYR) with the subscription
    beneath it. The plan is a ~30-day token cycle — monthly is the only window
    this provider has, so no primary/weekly percentage is published (the card's
    shortest bar is hardcoded "5-hour", and monthly data must never wear that
    label).
    """
    cookie = _key("HERMES_CUSTOM_ILMU_COOKIE", "ILMU_CONSOLE_COOKIE")
    if not cookie:
        return _result("ilmu", "ILMU", "usage", None, "%", error="no console session cookie")
    # The stored value is the cookie's bare value; a full Cookie header also works.
    headers = {"Cookie": cookie if "=" in cookie else f"{ILMU_COOKIE_NAME}={cookie}",
               "Accept": "application/json"}

    def sample() -> dict:
        """Both routes under one cache entry, each failure local to its own key —
        a failed wallet route must never cost the subscription beneath it."""
        def one(path: str) -> dict:
            try:
                return {"ok": True, "data": _get(ILMU_BASE + path, headers)}
            except Exception as e:  # noqa: BLE001 - never echo an exception payload
                error = _safe_error(e)
                # 401/403 is the cookie speaking: it expired, and the fix (re-paste)
                # is something the generic transport text cannot say.
                if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403):
                    error = "console session expired - re-paste the cookie"
                return {"ok": False, "error": error}
        return {"subscription": one("/api/subscriptions/current"),
                "payg": one("/api/payg/balance")}

    outcome = _dict(_cached("ilmu", sample))
    sub = _dict(outcome.get("subscription"))
    if sub.get("ok") is not True:
        # Prefer the subscription route's own failure; fall back to a bundle-level
        # one (the whole sample failing), so no authored reason is lost either way.
        return _result("ilmu", "ILMU", "usage", None, "%",
                       error=_unavailable(sub, _unavailable(outcome)))
    data = _dict(_dict(sub.get("data")).get("data"))
    subs = [s for s in (data.get("subscriptions") or []) if isinstance(s, dict)]
    if not subs:
        return _result("ilmu", "ILMU", "usage", None, "%", error="provider data unavailable")
    # The active entry is the live grant; a trailing cancelled or expired entry must
    # not mask it. The top-level tokensUsed is dead weight (observed 0 while the
    # entry below reported 24.4M used), so only the entry's own numbers are read.
    active = next((s for s in subs if s.get("status") == "active"), subs[0])
    grant = _number(active.get("seatTokensGranted"))
    if grant is None:
        grant = _number(active.get("tokenGrant"))
    if grant is None:
        grant = _number(data.get("tokenLimit"))
    left = _number(active.get("tokensRemaining"))
    if left is None:
        left = _number(data.get("tokenBalance"))
    used = _number(active.get("tokensUsed"))
    # Top-up packs extend the same pool, so their grant and remainder fold into the
    # period figures; a missing pack field reads as 0.
    if left is not None:
        left += _number(active.get("packTokensRemaining")) or 0
    if grant is not None:
        grant += _number(active.get("packTokensGranted")) or 0
    if grant is None and left is not None and used is not None:
        grant = used + left
    period_end = active.get("currentPeriodEnd") or data.get("currentPeriodEnd")
    # A percentage only while the period is live: once it has ended, the figures may
    # already belong to the next period, and a dead period's gauge must not render.
    live = _future(period_end)
    pct = None
    if active.get("status") == "active" and live and grant is not None and grant > 0 \
            and left is not None:
        pct = round(max(0.0, min(100.0, (grant - left) / grant * 100)), 1)
    period_end_iso = _iso_date(period_end)
    parts: list[str] = []
    if left is not None and grant is not None:
        parts.append(f"{_tokens(left)} of {_tokens(grant)} tokens left")
    if pct is not None:
        if period_end_iso:
            parts.append(f"resets {period_end_iso[:10]}")
    elif active.get("status") == "active" and period_end_iso and not live:
        # Say why there is no gauge: the period ended, which a bare absence cannot.
        parts.append("plan period ended")
    cancelled_at = active.get("cancelledAt") or data.get("cancelledAt")
    if cancelled_at and active.get("autoRenew", data.get("autoRenew")) is not True:
        parts.append("plan cancelled (no auto-renew)")
    plan = (active.get("planName") or active.get("planId")
            or data.get("planName") or data.get("planId"))
    # The PAYG wallet is the headline and the subscription the detail beneath it, so
    # the credit no longer rides in the detail string (repeating the headline would be
    # noise). Money fields arrive as strings; `_number` parses them.
    payg = _dict(outcome.get("payg"))
    credit = None
    if payg.get("ok") is True:
        credit = _number(_dict(_dict(payg.get("data")).get("data")).get("available_myr"))
    # Wallet unreadable → the headline falls back to the plan percentage, a number the
    # provider really published: no invented 0.00 credit, no bare — while one exists.
    # A wallet that answers 0.00 is genuinely empty and keeps 0 as the headline.
    # kind stays "usage" (the subscription window), so the MYR figure never enters the
    # USD-only combined_balance.
    value, unit = (credit, "MYR") if credit is not None else (pct, "%")
    return _result("ilmu", "ILMU", "usage", value, unit, " · ".join(parts),
                   plan=plan, renewal_at=period_end, monthly_reset_at=period_end,
                   monthly_usage_percent=pct,
                   limit_reached=pct is not None and left is not None and left <= 0)


ADAPTERS = {
    "nous": nous,
    "claude": claude,
    "codex": codex,
    "openrouter": openrouter,
    "opencode": opencode,
    "commandcode": commandcode,
    "deepseek": deepseek,
    "zai": zai,
    "ilmu": ilmu,
}

ORDER = ["nous", "codex", "claude", "zai", "opencode", "commandcode", "deepseek", "openrouter", "ilmu"]

# Fallback identity for a crash inside an adapter: a crashed usage-only provider must
# not advertise itself as a balance provider (that would invent a phantom balance in
# the combined headline and in the UI's balance-provider test).
KINDS = {"nous": "balance", "commandcode": "balance", "openrouter": "balance", "deepseek": "balance", "zai": "balance",
         "claude": "usage", "codex": "usage", "opencode": "usage", "ilmu": "usage"}
LABELS = {"nous": "Nous Portal", "claude": "Claude", "codex": "Codex", "opencode": "OpenCode",
          "commandcode": "CommandCode", "openrouter": "OpenRouter", "deepseek": "DeepSeek", "zai": "Z.ai / GLM",
          "ilmu": "ILMU"}


@router.get("/summary")
def summary() -> dict:
    providers = []
    for pid in ORDER:
        try:
            providers.append(ADAPTERS[pid]())
        except Exception as e:  # noqa: BLE001
            kind = KINDS.get(pid, "balance")
            providers.append(_result(pid, LABELS.get(pid, pid), kind, None,
                                     "credits" if kind == "balance" else "%", error=_safe_error(e)))
    # Combined headline: sum of remaining balances (monetary-ish units),
    # plus count of providers in trouble.
    bal = sum(p["value"] for p in providers
              if p["kind"] == "balance" and p["ok"] and isinstance(p["value"], (int, float)))
    return {"providers": providers, "combined_balance": round(bal, 2), "ts": time.time()}


@router.post("/refresh")
def refresh() -> dict:
    # Refresh every normal provider, but retain the timestamped PAYG probe: it is a
    # billable request and its longer TTL must survive a user-initiated refresh.
    probe = _cache.get("zai:probe")
    _cache.clear()
    if probe is not None:
        _cache["zai:probe"] = probe
    return summary()


@router.post("/restart")
def restart(request: Request) -> dict:
    # Plugin routes are mounted only at backend startup, so reload this module in place.
    module_name = __name__
    old = sys.modules.get(module_name)
    if old is None or not getattr(old, "__file__", None):
        return {"ok": False, "error": "loaded plugin module has no usable file"}
    if not _RELOAD_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "reload already in progress"}
    try:
        path = Path(old.__file__).resolve()
        if not path.is_file():
            return {"ok": False, "error": "plugin module file does not exist"}
        if path.parent != Path(__file__).resolve().parent:
            return {"ok": False, "error": "refusing to reload a module outside the plugin directory"}
        try:
            spec = importlib.util.spec_from_file_location(module_name, path)
            if spec is None or spec.loader is None:
                raise ImportError("could not create module spec")
            new = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = new
            spec.loader.exec_module(new)
        except Exception as exc:  # noqa: BLE001
            sys.modules[module_name] = old
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
        if not isinstance(getattr(new, "router", None), APIRouter):
            sys.modules[module_name] = old
            return {"ok": False, "error": "reloaded module did not define an APIRouter"}
        # Carry the timestamped PAYG probe across the reload: it is a billable request with its
        # own TTL (see refresh()), so re-importing must not trigger a fresh one.
        probe = getattr(old, "_cache", {}).get("zai:probe")
        if probe is not None and hasattr(new, "_cache"):
            new._cache["zai:probe"] = probe
        app = request.app
        routes = list(app.router.routes)
        first = next((index for index, route in enumerate(routes) if _is_plugin_route(route)), None)
        if first is None:
            sys.modules[module_name] = old
            return {"ok": False, "error": "plugin routes are not mounted on this app"}
        # Build the replacements first, then assign once: one atomic swap, no window
        # where the namespace is unmounted, and never appended behind the app's
        # catch-all GET route (which would shadow every GET route this plugin owns).
        replacement = APIRouter()
        replacement.include_router(new.router, prefix=PLUGIN_PREFIX)
        kept = [route for route in routes if not _is_plugin_route(route)]
        app.router.routes = kept[:first] + list(replacement.routes) + kept[first:]
        app.openapi_schema = None  # dropped routes must not linger in a cached schema
        route_count = sum(_is_plugin_route(route) for route in app.router.routes)
        return {"ok": True, "module": module_name, "file": str(path), "pid": os.getpid(),
                "routes": route_count, "reloaded_at": _now().isoformat().replace("+00:00", "Z")}
    finally:
        _RELOAD_LOCK.release()


@router.get("/{provider_id}")
def one(provider_id: str) -> dict:
    if provider_id not in ADAPTERS:
        return {"error": f"unknown provider {provider_id!r}"}
    return ADAPTERS[provider_id]()
