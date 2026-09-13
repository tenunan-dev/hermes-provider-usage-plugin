# plugin_api.py — backend for the provider-balance desktop plugin.
# Mounted by the gateway at /api/plugins/provider-balance/*.
# Reads provider credentials from local Hermes env/auth files at request
# time; never logs secrets.
#
# Provider adapters return a normalised dict:
#   {"id", "label", "kind": "balance"|"usage", "value": float, "unit": str,
#    "detail": str, "ok": bool, "error": str|None, "ts": iso}
from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import APIRouter

router = APIRouter()

CACHE_TTL = 120  # seconds
_cache: dict[str, tuple[float, Any]] = {}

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
    except Exception as e:  # noqa: BLE001 - surface error to UI
        val = {"ok": False, "error": str(e)[:200]}
    _cache[key] = (now, val)
    return val


def _result(pid: str, label: str, kind: str, value, unit: str, detail: str = "", error: str | None = None) -> dict:
    return {
        "id": pid, "label": label, "kind": kind,
        "value": value, "unit": unit, "detail": detail,
        "ok": error is None, "error": error, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


# ---------------------------------------------------------------- adapters --

def deepseek() -> dict:
    key = _key("DEEPSEEK_API_KEY")
    if not key:
        return _result("deepseek", "DeepSeek", "balance", None, "USD", error="no API key")
    d = _cached("deepseek", lambda: _get(
        "https://api.deepseek.com/user/balance",
        {"Authorization": f"Bearer {key}"}))
    if "balance_infos" not in d:
        return _result("deepseek", "DeepSeek", "balance", None, "USD", error=str(d)[:200])
    bal = d["balance_infos"][0]
    return _result("deepseek", "DeepSeek", "balance",
                   float(bal["total_balance"]), bal["currency"],
                   f"avail {bal.get('granted_balance')}, pending {bal.get('topped_up_balance')}")


def openrouter() -> dict:
    key = _key("OPENROUTER_API_KEY")
    if not key:
        return _result("openrouter", "OpenRouter", "balance", None, "USD", error="no API key")
    d = _cached("openrouter", lambda: _get(
        "https://openrouter.ai/api/v1/key",
        {"Authorization": f"Bearer {key}"}))
    if "data" not in d:
        return _result("openrouter", "OpenRouter", "balance", None, "USD", error=str(d)[:200])
    data = d["data"]
    limit = data.get("limit")
    used = data.get("usage", 0.0)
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
        return _result("nous", "Nous Portal", "balance", None, "credits", error=str(d)[:200])
    paid = d.get("paid_service_access") or {}
    sub = d.get("subscription") or {}
    total = paid.get("total_usable_credits")
    if total is None:
        return _result("nous", "Nous Portal", "balance", None, "credits", error=str(d)[:200])
    detail = (f"plan {sub.get('plan', '?')}, renews {str(sub.get('current_period_end', '?'))[:10]}")
    return _result("nous", "Nous Portal", "balance", round(total, 2), "USD", detail)


def claude() -> dict:
    """Claude subscription usage via GET api.anthropic.com/api/oauth/usage.

    Token comes from Claude Code's ~/.claude/.credentials.json; Claude Code
    refreshes it on use, so an expired token means 'run claude once'.
    """
    token = _key("CLAUDE_CODE_OAUTH_TOKEN")
    tok_path = Path.home() / ".claude" / ".credentials.json"
    expires_at = None
    if not token:
        try:
            auth = json.loads(tok_path.read_text())
            oauth = auth.get("claudeAiOauth", {}) or {}
            token = oauth.get("accessToken")
            expires_at = oauth.get("expiresAt")  # unix ms
        except (OSError, AttributeError, json.JSONDecodeError):
            pass
    if not token:
        return _result("claude", "Claude", "usage", None, "%", error="no OAuth token")
    if isinstance(expires_at, (int, float)) and expires_at < time.time() * 1000:
        return _result("claude", "Claude", "usage", None, "%",
                       error="token expired — run `claude` once to refresh")

    def _fetch():
        req = urllib.request.Request(
            "https://api.anthropic.com/api/oauth/usage",
            headers={"Authorization": f"Bearer {token}",
                     "anthropic-beta": "oauth-2025-04-20"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode())

    d = _cached("claude", _fetch)
    if not isinstance(d, dict) or "five_hour" not in d:
        return _result("claude", "Claude", "usage", None, "%", error=str(d)[:200])
    five = d.get("five_hour") or {}
    week = d.get("seven_day") or {}
    util = five.get("utilization")
    pct = round(util * 100, 1) if isinstance(util, (int, float)) else None
    detail = (f"5h {pct}%, weekly {round(week.get('utilization', 0) * 100, 1)}%"
              if week else f"5h {pct}%")
    return _result("claude", "Claude", "usage", pct, "%", detail)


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
    if "rate_limit" not in d:
        return _result("codex", "Codex", "usage", None, "%", error=str(d)[:200])
    rl = d.get("rate_limit", {})
    five = rl.get("primary_window") or {}
    week = rl.get("secondary_window") or {}
    detail = (f"5h {five.get('used_percent')}%, weekly {week.get('used_percent')}%, "
              f"plan {d.get('plan_type', '?')}")
    return _result("codex", "Codex", "usage", five.get("used_percent"), "%", detail)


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
    usage = (d.get("usage") or {}) if isinstance(d, dict) else {}
    rolling = usage.get("rolling") or {}
    if not rolling:
        return _result("opencode", "OpenCode", "usage", None, "%", error=str(d)[:200])
    weekly = usage.get("weekly") or {}
    monthly = usage.get("monthly") or {}
    pct = rolling.get("percent")
    detail = f"5h {pct}%, weekly {weekly.get('percent', '—')}%"
    if monthly.get("status") == "rate-limited":
        detail += f" (monthly {monthly.get('percent')}% — limited)"
    return _result("opencode", "OpenCode", "usage", pct, "%", detail)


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
    credits = (d.get("credits") or {}) if isinstance(d, dict) else {}
    if not credits:
        return _result("commandcode", "CommandCode", "balance", None, "credits", error=str(d)[:200])
    total = sum(v for v in (credits.get("monthlyCredits"), credits.get("purchasedCredits"),
                            credits.get("freeCredits")) if isinstance(v, (int, float)))
    wl = d.get("windowLimits") or {}
    five = wl.get("fiveHour") or {}
    detail = f"5h {five.get('used')}/{five.get('cap')}, weekly cap {(wl.get('weekly') or {}).get('cap')}"
    return _result("commandcode", "CommandCode", "balance", round(total, 2), "credits", detail)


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
            providers.append(_result(pid, pid, "balance", None, "", error=str(e)[:200]))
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
