# Hermes Provider Usage Plugin — Hermes desktop plugin

Statusbar chip (`Σ $x.xx`) + right pane with a per-provider breakdown, plus a
⌘K **Refresh provider balances** command.

Open the statusbar card and use the **Providers** checkboxes to show or hide
providers. All seven providers are visible by default. The selection applies
immediately to card rows, usage-window counts, the statusbar headline, and the
right pane (including combined balances). It is saved in namespaced
`ctx.storage` as `visibleProviderIds` and survives plugin reloads and app restarts.
Stored arrays are filtered to known IDs; malformed settings default to all.
You can hide every provider and use the same checkboxes to show them again.

## Installed layout

Plugin root is **profile-scoped** — under a named profile `HERMES_HOME` *is* the
profile dir, so this lives at `~/.hermes/profiles/coding/plugins/provider-balance/`:

```
plugin.yaml                  agent half (backend + desktop only, no tools)
dashboard/manifest.json      { "api": "plugin_api.py", "name": "provider-balance" }
dashboard/plugin_api.py      FastAPI router → /api/plugins/provider-balance/*
desktop/plugin.js            chip + pane + ⌘K command
```

Source of truth for both halves: this folder (`backend/plugin_api.py`,
`desktop-plugin/plugin.js`). Install = copy those two files into the plugin tree
above; no build step.

```
# sync source → installed plugin
cp backend/plugin_api.py      ~/.hermes/profiles/coding/plugins/provider-balance/dashboard/
cp desktop-plugin/plugin.js   ~/.hermes/profiles/coding/plugins/provider-balance/desktop/
```

## Tests

```
node --check desktop-plugin/plugin.js
node --experimental-vm-modules --test desktop-plugin/plugin.test.mjs
~/.hermes/hermes-agent/venv/bin/python -m unittest discover -s backend -p test_metadata.py
~/.hermes/hermes-agent/venv/bin/python backend/test_routes.py   # FastAPI TestClient: /summary, /refresh, /{id}
~/.hermes/hermes-agent/venv/bin/python backend/smoke_test.py    # adapters only, redacted table
```

`test_metadata.py` covers provider payloads, date normalization, partial windows,
and secret-safe errors without network access. `test_routes.py` imports this
checkout, asserts the metadata contract, and mounts the router exactly like the
gateway does and exercises real HTTP against live provider APIs.

## Verified endpoints (Sep 2026, live-tested)

| Provider | Endpoint | Auth | Notes |
|---|---|---|---|
| Nous Portal | `GET {portal}/api/oauth/account` | `auth.json` → `providers.nous.access_token` | `paid_service_access.total_usable_credits`; found via `hermes_cli/nous_account.py`. No `hermes portal usage` subcommand exists |
| Claude | `GET https://api.anthropic.com/api/oauth/usage` + `anthropic-beta: oauth-2025-04-20` | macOS login keychain `Claude Code-credentials` (freshest) → `~/.claude/.credentials.json`, else `CLAUDE_CODE_OAUTH_TOKEN` | `five_hour`/`seven_day` `.utilization` are **0–100 percentages** (distinct from fractional rate-limit headers). The CLI rewrites the file only occasionally, so the file can read hours expired while the account works — expiry is decided by the API's own 401, not by the file |
| Codex | `GET https://chatgpt.com/backend-api/wham/usage` + `chatgpt-account-id` | `~/.codex/auth.json` → `tokens.access_token` | `rate_limit` **singular**: `primary_window` (5h) + `secondary_window` (weekly) |
| OpenCode | `GET https://opencode.ai/zen/go/v1/usage` | `~/.local/share/opencode/auth.json` → `opencode-go.key` | needs **any `User-Agent`** or it 403s; `usage.{rolling,weekly,monthly}.percent`; no balance API exists |
| CommandCode | `GET https://api.commandcode.ai/alpha/billing/credits` | `~/.commandcode/auth.json` → `apiKey` | host is `api.commandcode.ai`, not `commandcode.ai`; add `User-Agent: cli` + `x-command-code-version`; `credits` + `windowLimits` |
| OpenRouter | `GET https://openrouter.ai/api/v1/key` | `OPENROUTER_API_KEY` | per-key limit/usage; `/credits` needs a management key |
| DeepSeek | `GET https://api.deepseek.com/user/balance` | `DEEPSEEK_API_KEY` | amounts are strings |

Credential lookup searches the profile home **and** `~/.hermes` for both `.env`
and `auth.json` (via `hermes_constants.get_hermes_home()`), so keys resolve
under both the default and named profiles.

## Failure reporting

An adapter that cannot read a provider carries the reason rather than a generic
message: `provider request failed (HTTP 403)`, `provider request timed out`,
`provider unreachable`, a missing credential, or `provider data unavailable` when the
provider answered with an unexpected shape. The card renders that as local copy —
403 "refused this request", 429 "rate limiting this check", 5xx "server error",
timeouts, unreachable hosts, missing credentials — and never echoes the raw provider
text. A crashed adapter keeps its own identity (`kind`, `unit`, label) in the summary
fallback, so a failed usage-only provider is not reported as a balance provider.

## Sharing safely

This repository contains only provider names, endpoint URLs, parsing logic, and
credential *lookup* paths. It does not contain provider keys or OAuth tokens.
Copy `.env.example` to `.env` only for local use; `.env` and provider auth files
are ignored by Git. Provider credentials remain in the user's local Hermes,
Claude, Codex, OpenCode, or CommandCode auth locations and are read at runtime.
Run a secret scan before publishing:

```
git status --short
git ls-files | grep -E '(^|/)(\.env|auth\.json|.*credentials\.json)$'   # should print nothing
git diff --check
```

Never paste a real key into source code, tests, README examples, screenshots,
or commit messages. If a real key was ever committed, revoke it at the provider
before sharing the repository; deleting it in a later commit is not sufficient.

## Enabling (done / manual state)

1. ✅ `hermes plugins enable provider-balance` → in `plugins.enabled` of the
   profile config.
2. ⬜ **Restart the Hermes app / its backend server.** The Python backend is
   imported only at server start (`_mount_plugin_api_routes()`), so a running
   app will show the pane but `ctx.rest` errors until the restart. The JS half
   alone can be picked up with ⌘K → **Reload desktop plugins**.
3. ✅ `defaultEnabled: true` is set on the plugin, so it registers on load; if
   it still shows off, enable **Hermes Provider Usage Plugin** in Settings → Plugins.

## Known limits

- Combined headlines total visible `kind=balance` providers separately by unit
  (USD and credits).
- Snapshots are cached 120s server-side; the pane polls every 2 min.
- OpenRouter appears as an error row until a key is configured.
- OpenCode has no balance API (feature request open upstream), so it reports
  usage windows only.

## Structured provider metadata

Every normalized provider result includes nullable `plan`, `renewal_at`,
`next_reset_at`, `weekly_reset_at`, and `monthly_reset_at` fields plus
`primary_usage_percent` (5-hour), `weekly_usage_percent`, and
`monthly_usage_percent`, alongside the existing `detail` text and an `unlimited`
flag (a provider that answered and reports no ceiling at all). Timestamps
normalize to ISO UTC; date-only renewals stay date-only. Missing or invalid dates
are null, and a window a provider does not publish stays null rather than being
inferred — DeepSeek and OpenRouter leave all of them null, Claude and Codex have
no monthly window at all, and a period end with no measurable allowance (Nous
Free) reports the date but no percentage. The single derived value in the whole
contract is CommandCode's monthly gauge, described below.

Monthly data is read from what each provider actually publishes:

| Provider | Monthly source | Reset shown |
|---|---|---|
| Nous Portal | `subscription.monthly_credits` vs `credits_remaining` | `current_period_end` (also the renewal) |
| OpenCode | `usage.monthly.{percent,resetsAt}` — needs an active OpenCode Go subscription | `usage.monthly.resetsAt` |
| CommandCode | derived from period grant and consumption, see below | `/alpha/billing/subscriptions` period end |

CommandCode publishes no monthly cap, so its monthly gauge is **derived** from the
two numbers it does report for the billing period: credits still remaining
(`credits.monthlyCredits`) plus credits already consumed
(`/alpha/usage/summary.totalMonthlyCredits`). Three things make that safe to
publish: all three CommandCode routes are sampled under one cache entry, so the
two numbers always come from the same instant; the consumption figure is accepted
only when `periodBasis` says `billing-period`; and no percentage is emitted at all
unless the period end is known, so a figure never travels without its month. Two
acknowledged limits: the gauge assumes the monthly bucket is what those requests
consumed (a top-up lives in `purchasedCredits` outside it), and Nous's
`(granted − remaining)` ratio is clamped at 0%, so rollover credits that exceed
the grant read as 0% rather than a negative use.

A subscription period end is both the monthly window reset and the renewal, so the
card shows it once, under "Renews". The comparison is on the parsed instant, not
the formatted text, so the same moment written date-only in one field and as a
timestamp in the other still collapses to one row while genuine seconds-apart
resets stay separate.

The click-open card displays labeled metadata and primary/weekly/monthly usage
bars. `primary_usage_percent`, `weekly_usage_percent`, `monthly_usage_percent`,
and `limit_reached` drive
status colors: green below 60%, accent from 60%, and red from 90% or when limited
or unavailable. The highest window decides the dot for usage- and balance-kind
rows alike, so a balance provider whose monthly allowance is nearly spent reads
red beside a funded balance — the window bar under it shows why. A bar renders
only for a window the provider publishes, so
Claude shows two bars and CommandCode three. Colors use Hermes theme variables,
with `--dt-destructive` as a fallback for hosts without `--ui-danger`. Provider
errors use safe local copy.

A zero `value` on a `kind=balance` provider is red ("Balance depleted") unless its
plan is explicitly free/trial/none, where it stays neutral grey ("No credits") — a
Free plan holding no credit is not a fault. A **missing** plan counts as paid
(DeepSeek and OpenRouter have no subscription concept), so an exhausted prepaid
balance still reads red. A provider that reports no balance at all (OpenRouter with
no per-key limit) stays accent "Usage unavailable" — there is no zero to colour.
CommandCode's `limit_reached` reflects a per-window hit
(`exceeded` on a window or on `windowLimits`, or a fully consumed window while
`windowLimits.limited` is set) and never the provider's "limits are configured"
flag, which is true on a healthy account. Hiding every balance provider (the
statusbar card's checkboxes) shows "No balance providers" rather than an error.
