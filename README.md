# Provider Balance — Hermes desktop status bar

Statusbar chip (`Σ $x.xx`) + right pane with a per-provider breakdown, plus a
⌘K **Refresh provider balances** command.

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
~/.hermes/hermes-agent/venv/bin/python backend/test_routes.py   # FastAPI TestClient: /summary, /refresh, /{id}
~/.hermes/hermes-agent/venv/bin/python backend/smoke_test.py    # adapters only, redacted table
```

`test_routes.py` is the meaningful one: it mounts the router exactly like the
gateway does and exercises real HTTP against live provider APIs.

## Verified endpoints (Sep 2026, live-tested)

| Provider | Endpoint | Auth | Notes |
|---|---|---|---|
| Nous Portal | `GET {portal}/api/oauth/account` | `auth.json` → `providers.nous.access_token` | `paid_service_access.total_usable_credits`; found via `hermes_cli/nous_account.py`. No `hermes portal usage` subcommand exists |
| Claude | `GET https://api.anthropic.com/api/oauth/usage` + `anthropic-beta: oauth-2025-04-20` | `~/.claude/.credentials.json` → `claudeAiOauth.accessToken` | `five_hour`/`seven_day` `.utilization` are **0–1 fractions**; expired `expiresAt` is reported as "run `claude` once" |
| Codex | `GET https://chatgpt.com/backend-api/wham/usage` + `chatgpt-account-id` | `~/.codex/auth.json` → `tokens.access_token` | `rate_limit` **singular**: `primary_window` (5h) + `secondary_window` (weekly) |
| OpenCode | `GET https://opencode.ai/zen/go/v1/usage` | `~/.local/share/opencode/auth.json` → `opencode-go.key` | needs **any `User-Agent`** or it 403s; `usage.{rolling,weekly,monthly}.percent`; no balance API exists |
| CommandCode | `GET https://api.commandcode.ai/alpha/billing/credits` | `~/.commandcode/auth.json` → `apiKey` | host is `api.commandcode.ai`, not `commandcode.ai`; add `User-Agent: cli` + `x-command-code-version`; `credits` + `windowLimits` |
| OpenRouter | `GET https://openrouter.ai/api/v1/key` | `OPENROUTER_API_KEY` | per-key limit/usage; `/credits` needs a management key |
| DeepSeek | `GET https://api.deepseek.com/user/balance` | `DEEPSEEK_API_KEY` | amounts are strings |

Credential lookup searches the profile home **and** `~/.hermes` for both `.env`
and `auth.json` (via `hermes_constants.get_hermes_home()`), so keys resolve
under both the default and named profiles.

## Enabling (done / manual state)

1. ✅ `hermes plugins enable provider-balance` → in `plugins.enabled` of the
   profile config.
2. ⬜ **Restart the Hermes app / its backend server.** The Python backend is
   imported only at server start (`_mount_plugin_api_routes()`), so a running
   app will show the pane but `ctx.rest` errors until the restart. The JS half
   alone can be picked up with ⌘K → **Reload desktop plugins**.
3. ✅ `defaultEnabled: true` is set on the plugin, so it registers on load; if
   it still shows off, enable **Provider Balance** in Settings → Plugins.

## Known limits

- The combined headline sums `kind=balance` providers in mixed units
  (USD + CommandCode credits) — read it as a rough single number.
- Snapshots are cached 120s server-side; the pane polls every 2 min.
- OpenRouter appears as an error row until a key is configured.
- OpenCode has no balance API (feature request open upstream), so it reports
  usage windows only.
