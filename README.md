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
| Claude | `GET https://api.anthropic.com/api/oauth/usage` + `anthropic-beta: oauth-2025-04-20` | `~/.claude/.credentials.json` → `claudeAiOauth.accessToken` | `five_hour`/`seven_day` `.utilization` are **0–100 percentages** (distinct from fractional rate-limit headers); expired `expiresAt` is reported as "run `claude` once" |
| Codex | `GET https://chatgpt.com/backend-api/wham/usage` + `chatgpt-account-id` | `~/.codex/auth.json` → `tokens.access_token` | `rate_limit` **singular**: `primary_window` (5h) + `secondary_window` (weekly) |
| OpenCode | `GET https://opencode.ai/zen/go/v1/usage` | `~/.local/share/opencode/auth.json` → `opencode-go.key` | needs **any `User-Agent`** or it 403s; `usage.{rolling,weekly,monthly}.percent`; no balance API exists |
| CommandCode | `GET https://api.commandcode.ai/alpha/billing/credits` | `~/.commandcode/auth.json` → `apiKey` | host is `api.commandcode.ai`, not `commandcode.ai`; add `User-Agent: cli` + `x-command-code-version`; `credits` + `windowLimits` |
| OpenRouter | `GET https://openrouter.ai/api/v1/key` | `OPENROUTER_API_KEY` | per-key limit/usage; `/credits` needs a management key |
| DeepSeek | `GET https://api.deepseek.com/user/balance` | `DEEPSEEK_API_KEY` | amounts are strings |

Credential lookup searches the profile home **and** `~/.hermes` for both `.env`
and `auth.json` (via `hermes_constants.get_hermes_home()`), so keys resolve
under both the default and named profiles.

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
`next_reset_at`, and `weekly_reset_at` fields alongside the existing `detail`
text. Timestamps normalize to ISO UTC; date-only renewals stay date-only. Missing
or invalid dates are null. DeepSeek and OpenRouter leave these fields null.

The click-open card displays labeled metadata and primary/weekly usage bars.
`primary_usage_percent`, `weekly_usage_percent`, and `limit_reached` drive
status colors: green below 60%, accent from 60%, and red from 90% or when limited
or unavailable. Colors use Hermes theme variables, with `--dt-destructive` as
a fallback for hosts without `--ui-danger`. Provider errors use safe local copy.
