/**
 * provider-balance — Hermes desktop plugin.
 * Statusbar chip: combined remaining balance/credits across providers.
 * Pane: mirrors the chip's popup card (rich rows, windows, actions, settings).
 * Backend: ../dashboard/plugin_api.py (→ /api/plugins/provider-balance/*).
 */
import {
  cn, haptic, host, queryClient,
  useQuery, useMutation,
  Popover, PopoverContent, PopoverTrigger,
  STATUSBAR_AREAS, PANES_AREA, PALETTE_AREA,
} from '@hermes/plugin-sdk'
import { useSyncExternalStore } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'provider-balance'
const QK = ['provider-balance', 'summary']
const VISIBLE_PROVIDERS_KEY = 'visibleProviderIds'
const REFRESH_MINUTES_KEY = 'refreshMinutes'
const REFRESH_MINUTES = [2, 5, 10]
// Keep the selectable IDs aligned with backend ORDER, even when data is unavailable.
const PROVIDERS = [
  { id: 'nous', label: 'Nous Portal' },
  { id: 'codex', label: 'Codex' },
  { id: 'claude', label: 'Claude' },
  { id: 'zai', label: 'Z.ai / GLM' },
  { id: 'opencode', label: 'OpenCode' },
  { id: 'commandcode', label: 'CommandCode' },
  { id: 'deepseek', label: 'DeepSeek' },
  { id: 'openrouter', label: 'OpenRouter' },
  { id: 'ilmu', label: 'ILMU' },
]
const PROVIDER_IDS = PROVIDERS.map(p => p.id)
// 'No such API endpoint' is the dashboard's 404 for an unmounted plugin route:
// the Python backend is only imported at server start, and only for plugins in
// that profile's `plugins.enabled` allow-list. Say so instead of blaming the
// network, because the fix is a config change plus a backend restart.
const UNMOUNTED_BACKEND = /no such api endpoint|not found|\b404\b/i
const REMOUNT_HINT =
  'The plugin backend is not mounted on this profile. Run `hermes plugins enable provider-balance`, then quit and reopen Hermes.'

function backendHint(...errors) {
  return errors.some(e => e && UNMOUNTED_BACKEND.test(String(e.message || e))) ? ` ${REMOUNT_HINT}` : ''
}

function createProviderVisibility(storage) {
  const stored = storage.get(VISIBLE_PROVIDERS_KEY, PROVIDER_IDS)
  // Malformed settings fall back to all; an empty array deliberately hides all.
  let visibleIds = Array.isArray(stored)
    ? PROVIDER_IDS.filter(id => stored.includes(id))
    : [...PROVIDER_IDS]
  const listeners = new Set()
  return {
    getSnapshot: () => visibleIds,
    subscribe(listener) {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    setVisible(id, visible) {
      if (!PROVIDER_IDS.includes(id) || visibleIds.includes(id) === visible) return
      const next = PROVIDER_IDS.filter(knownId => knownId === id ? visible : visibleIds.includes(knownId))
      storage.set(VISIBLE_PROVIDERS_KEY, next)
      visibleIds = next
      listeners.forEach(listener => listener())
    },
  }
}

function createRefreshInterval(storage) {
  const stored = storage.get(REFRESH_MINUTES_KEY, 2)
  let minutes = REFRESH_MINUTES.includes(stored) ? stored : 2
  const listeners = new Set()
  return {
    getSnapshot: () => minutes,
    subscribe(listener) {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    set(value) {
      if (!REFRESH_MINUTES.includes(value) || minutes === value) return
      storage.set(REFRESH_MINUTES_KEY, value)
      minutes = value
      listeners.forEach(listener => listener())
    },
  }
}

function visibleProviders(data, visibleIds) {
  return (data?.providers ?? []).filter(p => visibleIds.includes(p.id))
}

function ProviderSettings({ visibleIds, onVisibilityChange }) {
  return jsxs('fieldset', {
    style: { minWidth: 0, margin: '8px 0', padding: '8px 0 0', border: 0, borderTop: '1px solid var(--ui-stroke-secondary)' },
    children: [
      jsx('legend', {
        className: 'text-[0.6875rem] font-medium text-(--ui-text-secondary)',
        style: { padding: '0 6px 0 0' },
        children: 'Providers',
      }),
      jsx('div', {
        style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(125px, 1fr))', gap: '2px 12px' },
        children: PROVIDERS.map(p => jsxs('label', {
          className: 'rounded text-[0.6875rem] text-(--ui-text-secondary) hover:bg-(--chrome-action-hover)',
          style: { display: 'flex', alignItems: 'center', gap: 6, minHeight: 28, cursor: 'pointer' },
          children: [
            jsx('input', {
              type: 'checkbox',
              checked: visibleIds.includes(p.id),
              onChange: event => onVisibilityChange(p.id, event.target.checked),
              style: { appearance: 'auto', accentColor: 'var(--ui-accent)', width: 14, height: 14, margin: 0, flexShrink: 0 },
            }),
            p.label,
          ],
        }, p.id)),
      }),
    ],
  })
}

function RefreshSettings({ minutes, onChange }) {
  return jsxs('fieldset', {
    style: { minWidth: 0, margin: '8px 0', padding: '8px 0 0', border: 0, borderTop: '1px solid var(--ui-stroke-secondary)' },
    children: [
      jsx('legend', {
        className: 'text-[0.6875rem] font-medium text-(--ui-text-secondary)',
        style: { padding: '0 6px 0 0' },
        children: 'Refresh',
      }),
      jsx('div', {
        style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(80px, 1fr))', gap: '2px 12px' },
        children: REFRESH_MINUTES.map(value => jsxs('label', {
          className: 'rounded text-[0.6875rem] text-(--ui-text-secondary) hover:bg-(--chrome-action-hover)',
          style: { display: 'flex', alignItems: 'center', gap: 6, minHeight: 28, cursor: 'pointer' },
          children: [
            jsx('input', {
              type: 'radio',
              name: 'refreshMinutes',
              value,
              checked: minutes === value,
              onChange: () => onChange(value),
              style: { appearance: 'auto', accentColor: 'var(--ui-accent)', width: 14, height: 14, margin: 0, flexShrink: 0 },
            }),
            `${value} min`,
          ],
        }, value)),
      }),
    ],
  })
}

function fmt(v, unit) {
  if (v === null || v === undefined) return '—'
  if (unit === '%') return `${Math.round(v)}%`
  if (unit === 'credits') return `${Number(v).toFixed(2)}cr`
  if (unit === 'MYR') return formatMoney(v, 'MYR')
  return formatMoney(v)
}

// '$' attaches straight to its amount; the ringgit prefix reads as a word, so it
// takes a space (RM 13.06).
function formatMoney(v, currency = 'USD') {
  const symbol = currency === 'MYR' ? 'RM ' : '$'
  const amount = Number(v)
  return amount < 0 ? `-${symbol}${Math.abs(amount).toFixed(2)}` : `${symbol}${amount.toFixed(2)}`
}

function useSummary(load, minutes) {
  return useQuery({
    queryKey: QK,
    queryFn: () => load('/summary'),
    refetchInterval: minutes * 60_000,
  })
}

function displayValue(p) {
  if (!p.ok || p.error) return `Unavailable${p.unit ? ` · ${p.unit}` : ''}`
  // The provider answered but publishes no headline number: an unbounded account has a
  // name, a missing window does not (the bars under the row carry those percentages).
  // ILMU can only reach this '—' when the provider published neither its wallet nor a
  // live plan percentage (the backend swaps in the percentage when the wallet route
  // fails), so it is a real absence, not a broken row: the subscription detail and
  // metadata beneath still tell the story.
  if (!Number.isFinite(p.value)) return p.unlimited ? 'Unlimited'
    : p.kind === 'balance' && typeof p.detail === 'string' && p.detail.trim() ? p.detail : '—'
  if (p.unit === '%') return `${Math.round(p.value)}% used`
  if (p.unit === 'credits') return `${Number(p.value).toFixed(2)} credits`
  if (p.unit === 'USD') return `${formatMoney(p.value)} USD`
  // ILMU's wallet publishes in ringgit; the RM prefix names its currency, so unlike
  // the ambiguous $ it needs no unit suffix.
  if (p.unit === 'MYR') return formatMoney(p.value, 'MYR')
  return `${p.value} ${p.unit || ''}`.trim()
}

function usagePercent(p) {
  if (!p.ok || p.error) return null
  const value = p.primary_usage_percent ?? (p.unit === '%' ? p.value : null)
  return Number.isFinite(value) ? Math.max(0, Math.min(100, value)) : null
}

function usageColor(percent) {
  return percent >= 90 ? 'var(--ui-danger, var(--dt-destructive))' : percent >= 60 ? 'var(--ui-accent)' : 'var(--ui-success)'
}

// A zero balance is only reassuring when the account is explicitly free. A
// MISSING plan means "no subscription concept" (DeepSeek, OpenRouter), where a
// zero balance really is out of money, so only free/trial/none are exempt.
function isFreePlan(plan) {
  if (typeof plan !== 'string') return false
  // Split camelCase ("FreeTier") and read the FIRST word: a genuinely free account
  // leads with it, while "Freemium Plus" and "Post-Trial" are paid plans that merely
  // contain a free-sounding word, and a depleted balance there is real.
  const [first = ''] = plan.trim().replace(/([a-z])([A-Z])/g, '$1 $2').trim().split(/\s+/)
  return ['free', 'trial', 'none'].includes(first.toLowerCase())
}

function emptiedBalanceStatus(p) {
  return isFreePlan(p.plan)
    ? { color: 'var(--ui-text-tertiary)', label: 'No credits' }
    : { color: 'var(--ui-danger, var(--dt-destructive))', label: 'Balance depleted' }
}

function providerStatus(p) {
  if (!p.ok || p.error) return { color: 'var(--ui-danger, var(--dt-destructive))', label: 'Unavailable' }
  if (p.limit_reached) return { color: 'var(--ui-danger, var(--dt-destructive))', label: 'Rate limit reached' }
  // Checked before the windows: a window-limited provider (CommandCode) with an
  // empty balance — including an OpenRouter key without a spend ceiling — would
  // otherwise render a healthy-looking "Low usage" or "No limit set".
  if (p.kind === 'balance' && Number.isFinite(p.value) && p.value <= 0) return emptiedBalanceStatus(p)
  // An unbounded key with money in its wallet (or no wallet figure) is healthy, not
  // "usage unavailable".
  if (p.unlimited) return { color: 'var(--ui-success)', label: 'No limit set' }
  const windows = [usagePercent(p), p.weekly_usage_percent, p.monthly_usage_percent].filter(Number.isFinite)
  if (windows.length) {
    const highest = Math.max(...windows)
    return { color: usageColor(highest), label: highest >= 90 ? 'High usage' : highest >= 60 ? 'Moderate usage' : 'Low usage' }
  }
  if (Number.isFinite(p.value)) return { color: 'var(--ui-success)', label: 'Healthy' }
  return { color: 'var(--ui-accent)', label: 'Usage unavailable' }
}

function formatDate(value) {
  if (typeof value !== 'string' || !value.trim()) return null
  const dateOnly = /^\d{4}-\d{2}-\d{2}$/.test(value)
  const date = new Date(dateOnly ? `${value}T00:00:00Z` : value)
  if (!Number.isFinite(date.getTime())) return null
  return new Intl.DateTimeFormat(undefined, dateOnly
    ? { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' }
    : { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' }
  ).format(date)
}

// Compare instants, not display strings: the same moment can arrive in different
// shapes (date-only vs timestamp) and two different moments can share a minute.
function sameInstant(a, b) {
  const left = typeof a === 'string' ? Date.parse(a) : NaN
  const right = typeof b === 'string' ? Date.parse(b) : NaN
  return Number.isFinite(left) && Number.isFinite(right) && left === right
}

function ProviderMetadata({ p }) {
  const renews = formatDate(p.renewal_at)
  const monthlyReset = formatDate(p.monthly_reset_at)
  const entries = [
    ['Next reset', formatDate(p.next_reset_at)],
    ['Weekly reset', formatDate(p.weekly_reset_at)],
    // A subscription period end is both the monthly window reset and the renewal;
    // show it once, under the label that carries more meaning to the reader.
    ['Monthly reset', sameInstant(p.monthly_reset_at, p.renewal_at) ? null : monthlyReset],
    // Plan is only shown when the provider publishes one (Codex plus, Nous Free,
    // CommandCode goat). "Plan absent" is not data: rendering a "No plan" placeholder
    // for balance-only providers (OpenRouter, DeepSeek) manufactures a fact.
    ['Plan', p.ok && !p.error && typeof p.plan === 'string' && p.plan.trim() ? p.plan.trim() : null],
    ['Renews', renews],
  ].filter(([, value]) => value)
  if (!entries.length) return null
  return jsx('dl', {
    style: { display: 'grid', gridTemplateColumns: '5.5rem minmax(0, 1fr)', columnGap: 8, rowGap: 3, margin: 0, fontSize: '0.6875rem', lineHeight: 1.4 },
    children: entries.flatMap(([label, value]) => [
      jsx('dt', { style: { color: 'var(--ui-text-tertiary)' }, children: label }, `${label}-label`),
      jsx('dd', { style: { margin: 0, color: 'var(--ui-text-secondary)', overflowWrap: 'anywhere' }, children: value }, label),
    ]),
  })
}

function UsageBar({ provider, label, value }) {
  if (!Number.isFinite(value)) return null
  // Clamp once: the bar, the colour tier and the label must tell the same story.
  const percent = Math.max(0, Math.min(100, value))
  return jsxs('div', {
    style: { display: 'grid', gridTemplateColumns: '3.25rem minmax(0, 1fr) 4.5rem', alignItems: 'center', gap: 8, fontSize: '0.625rem', color: 'var(--ui-text-secondary)' },
    children: [
      jsx('span', { children: label }),
      jsx('div', {
        role: 'progressbar',
        'aria-label': `${provider} ${label.toLowerCase()} usage`,
        'aria-valuemin': 0,
        'aria-valuemax': 100,
        'aria-valuenow': percent,
        'aria-valuetext': `${Math.round(percent)}% used`,
        style: { height: 5, overflow: 'hidden', borderRadius: 999, background: 'var(--ui-stroke-tertiary)' },
        children: jsx('div', {
          style: { height: '100%', borderRadius: 'inherit', background: usageColor(percent), width: `${percent}%` },
        }),
      }),
      jsx('span', { style: { textAlign: 'right', fontVariantNumeric: 'tabular-nums' }, children: `${Math.round(percent)}% used` }),
    ],
  })
}

// Provider failures now arrive with their reason (HTTP code, timeout, unreachable,
// missing credentials), so say which one it was — a bare "could not load" is what made
// the card useless for telling a rate limit from a revoked key.
function providerError(error) {
  const message = String(error || '')
  // ILMU authenticates with a pasted console cookie, not an OAuth flow: both the
  // missing and the expired case must name that fix, which "sign in again" cannot.
  if (/console session cookie|ilmu_session|re-paste the cookie/i.test(message)) {
    return 'Sign in at console.ilmu.ai, copy the `ilmu_session` cookie into HERMES_CUSTOM_ILMU_COOKIE, then refresh.'
  }
  if (/expired|HTTP 401/i.test(message)) return 'Session expired. Sign in to the provider again, then refresh.'
  if (/HTTP 403/i.test(message)) {
    return 'The provider refused this request (403). Check the account plan or sign-in, then refresh.'
  }
  if (/HTTP 429|rate limit/i.test(message)) return 'The provider is rate limiting this check. Wait a moment, then refresh.'
  if (/HTTP 4\d\d/.test(message)) return 'The provider rejected this request. Check the account sign-in, then refresh.'
  if (/HTTP 5\d\d/.test(message)) return 'The provider had a server error. Try refreshing.'
  if (/timed out|timeout/i.test(message)) return 'Provider timed out. Try refreshing.'
  if (/unreachable/i.test(message)) return 'Could not reach the provider. Check the network, then refresh.'
  if (/no api ?key|no oauth token|no access token|no ~\//i.test(message)) {
    return 'No credentials found for this provider.'
  }
  return 'Could not load this provider. Try refreshing.'
}

function balanceSummary(providers) {
  // The backend combined_balance mixes currencies and credits; keep units separate.
  const totals = new Map()
  for (const p of providers) {
    if (p.ok && p.kind === 'balance' && p.unit && Number.isFinite(p.value)) {
      totals.set(p.unit, (totals.get(p.unit) || 0) + p.value)
    }
  }
  // No balance provider visible is a configuration choice, not a failure. Rows that
  // exist but cannot be read stay "Unavailable", and no rows at all means we know
  // nothing, so it must not claim a clean state either.
  if (!totals.size) {
    const balances = providers.filter(p => p.kind === 'balance')
    if (!providers.length) return 'Unavailable'
    // Only claim "Unlimited" when nothing failed: an unbounded account must not mask a
    // provider that could not be read at all.
    if (balances.some(p => p.unlimited) && !balances.some(p => !p.ok)) return 'Unlimited'
    return balances.length ? 'Unavailable' : 'No balance providers'
  }
  const parts = [...totals].map(([unit, value]) => displayValue({ ok: true, unit, value }))
  // An unbounded provider adds no number, but it is part of the picture — say so rather
  // than letting the total read as the whole balance.
  if (providers.some(p => p.kind === 'balance' && p.unlimited && !Number.isFinite(p.value))) parts.push('Unlimited')
  return parts.join(' + ')
}

function ProviderDetailRow({ p }) {
  const status = providerStatus(p)
  const failed = !p.ok || p.error
  const value = displayValue(p)
  const showDetail = p.primary_usage_percent === undefined
    || (p.kind === 'balance' && !p.plan && !p.renewal_at)
    || (p.id === 'opencode' && /monthly/.test(p.detail || ''))
    // A usage row with no 5-hour or weekly window (ILMU's cycle is monthly-only)
    // still has a story: its detail is the tokens-left line, not a duplicate bar.
    || (p.kind === 'usage' && !Number.isFinite(p.primary_usage_percent) && !Number.isFinite(p.weekly_usage_percent))
  return jsxs('div', {
    className: 'flex flex-col gap-1.5 border-b border-(--ui-stroke-tertiary) py-2.5 last:border-b-0',
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', flexWrap: 'wrap', gap: '4px 12px' },
        children: [
          jsxs('span', {
            className: 'min-w-0 text-[0.75rem] font-medium text-(--ui-text-secondary)',
            style: { display: 'inline-flex', alignItems: 'center', gap: 6, overflowWrap: 'anywhere' },
            children: [
              jsx('span', {
                role: 'img',
                'aria-label': status.label,
                title: status.label,
                style: { width: 6, height: 6, flexShrink: 0, borderRadius: '50%', background: status.color },
              }),
              p.label,
            ],
          }),
          jsx('span', {
            className: 'text-[0.75rem] font-medium tabular-nums',
            style: { color: status.color },
            children: value,
          }),
        ],
      }),
      // The 5-hour bar must draw only from a published 5-hour window: a provider
      // whose sole window is monthly (ILMU's 30-day token cycle) must not have that
      // figure relabelled as 5-hour. UsageBar renders nothing for non-finite values.
      jsx(UsageBar, { provider: p.label, label: '5-hour', value: failed ? null : p.primary_usage_percent }),
      jsx(UsageBar, { provider: p.label, label: 'Weekly', value: failed ? null : p.weekly_usage_percent }),
      jsx(UsageBar, { provider: p.label, label: 'Monthly', value: failed ? null : p.monthly_usage_percent }),
      failed ? jsx('div', {
        className: 'text-[0.6875rem] leading-snug',
        style: { color: 'var(--ui-danger, var(--dt-destructive))', overflowWrap: 'anywhere' },
        children: providerError(p.error),
      }) : jsxs('div', {
        style: { display: 'flex', flexDirection: 'column', gap: 4 },
        children: [
          // Keep legacy details and balance/cap information without repeating metadata.
          p.detail && showDetail && p.detail !== value ? jsx('div', {
            className: 'text-[0.6875rem] leading-snug text-(--ui-text-secondary)',
            style: { overflowWrap: 'anywhere' },
            children: p.detail,
          }) : null,
        ],
      }),
      jsx(ProviderMetadata, { p }),
    ],
  })
}

function ProviderDetails({ data, visibleIds, onVisibilityChange, refreshMinutes, onRefreshMinutesChange, onRefresh, refreshing, onRestart, restarting, loading, error, variant = 'popover' }) {
  const providers = visibleProviders(data, visibleIds)
  const usage = providers.filter(p => p.kind === 'usage')
  const failed = providers.filter(p => !p.ok).length
  return jsxs('div', {
    className: 'p-3 text-[0.75rem]',
    // The pane keeps its own scrolling container; the popover scrolls itself.
    style: variant === 'pane'
      ? { height: '100%', overflowY: 'auto' }
      : { maxHeight: 'min(560px, var(--radix-popover-content-available-height, 70vh))', overflowY: 'auto' },
    'aria-busy': refreshing,
    children: [
      jsxs('div', {
        className: 'mb-2 flex items-start justify-between gap-4',
        children: [
          jsxs('div', {
            children: [
              jsx('h2', { className: 'text-[0.75rem] font-medium text-foreground', style: { margin: 0 }, children: 'Provider Usage' }),
              jsx('div', { className: 'mt-0.5 text-[0.6875rem] text-muted-foreground', children: 'Balances and rate-limit windows' }),
            ],
          }),
          jsxs('div', {
            className: 'flex shrink-0 items-center gap-1',
            children: [
              jsx('button', {
                type: 'button',
                className: 'shrink-0 rounded px-1.5 py-0.5 text-[0.625rem] text-(--ui-text-tertiary) transition-colors hover:bg-(--chrome-action-hover) hover:text-foreground',
                'aria-label': "Restart this plugin's backend (reloads plugin_api.py without restarting the app)",
                onClick: onRestart,
                disabled: restarting,
                style: { minHeight: 28, opacity: restarting ? 0.6 : 1 },
                children: restarting ? 'Restarting…' : 'Restart backend',
              }),
              jsx('button', {
                type: 'button',
                className: 'shrink-0 rounded px-1.5 py-0.5 text-[0.625rem] text-(--ui-text-tertiary) transition-colors hover:bg-(--chrome-action-hover) hover:text-foreground',
                onClick: onRefresh,
                disabled: refreshing,
                style: { minHeight: 28, opacity: refreshing ? 0.6 : 1 },
                children: refreshing ? 'Refreshing…' : 'Refresh',
              }),
            ],
          }),
        ],
      }),
      data ? jsxs('div', {
        className: 'border-b border-(--ui-stroke-secondary) py-2.5',
        children: [
          jsx('div', { className: 'text-muted-foreground', children: 'Combined balance' }),
          jsx('div', { className: 'font-medium tabular-nums text-foreground', children: visibleIds.length ? balanceSummary(providers) : 'No providers selected' }),
          jsx('div', {
            className: 'mt-0.5 text-[0.6875rem] text-muted-foreground',
            children: `Usage windows: ${usage.filter(p => usagePercent(p) !== null).length} of ${usage.length} reporting${failed ? ` · ${failed} provider${failed === 1 ? '' : 's'} unavailable` : ''}`,
          }),
        ],
      }) : null,
      error ? jsx('div', {
        role: 'alert',
        className: 'py-2.5 text-[0.75rem] text-foreground',
        children: `${error}${data ? ' Showing the last available data.' : ''}`,
      }) : null,
      providers.length
        ? providers.map(p => jsx(ProviderDetailRow, { p }, p.id))
        : !error ? jsx('div', {
            role: 'status',
            className: 'py-4 text-[0.75rem] text-(--ui-text-secondary)',
            children: !visibleIds.length ? 'All providers are hidden. Select a provider above to show it.' : loading ? 'Loading provider data…' : 'No provider data available.',
          }) : null,
      jsx(ProviderSettings, { visibleIds, onVisibilityChange }),
      jsx(RefreshSettings, { minutes: refreshMinutes, onChange: onRefreshMinutesChange }),
      jsx('div', {
        className: 'mt-2 border-t border-(--ui-stroke-secondary) pt-2 text-[0.625rem] text-(--ui-text-quaternary)',
        children: variant === 'pane'
          ? `Refreshes every ${refreshMinutes} minutes`
          : `Refreshes every ${refreshMinutes} minutes · Esc or click outside to close`,
      }),
    ],
  })
}

// Shared refresh/restart mutations for every surface that renders the provider card,
// so the pane and the statusbar chip cannot drift apart in behaviour.
function useProviderActions(load) {
  const refresh = useMutation({
    mutationFn: () => load('/refresh', { method: 'POST' }),
    onSuccess: result => queryClient.setQueryData(QK, result),
  })
  const restart = useMutation({
    mutationFn: () => load('/restart', { method: 'POST' }),
    onSuccess: result => {
      if (result.ok === true) {
        queryClient.invalidateQueries({ queryKey: QK })
        host.notify({ kind: 'info', message: 'Plugin backend reloaded' })
      } else {
        host.notify({ kind: 'error', message: `Reload failed. ${result.error}` })
      }
    },
    onError: err => host.notify({ kind: 'error', message: `Reload failed. Try again.${backendHint(err)}` }),
  })
  return { refresh, restart }
}

function Chip({ load, visibility, refreshInterval }) {
  const visibleIds = useSyncExternalStore(visibility.subscribe, visibility.getSnapshot)
  const refreshMinutes = useSyncExternalStore(refreshInterval.subscribe, refreshInterval.getSnapshot)
  const q = useSummary(load, refreshMinutes)
  const data = q.data
  const label = !visibleIds.length ? 'Σ No providers' : data ? `Σ ${balanceSummary(visibleProviders(data, visibleIds))}` : q.isError ? 'Σ Unavailable' : 'Σ …'
  const { refresh, restart } = useProviderActions(load)
  return jsxs(Popover, {
    children: [
      jsx(PopoverTrigger, {
        asChild: true,
        children: jsx('button', {
          className: cn(
            'inline-flex h-full items-center gap-1 px-1.5 text-[0.6875rem] transition-colors',
            'text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground'
          ),
          type: 'button',
          'aria-label': `Open provider usage details: ${label}`,
          children: label,
        }),
      }),
      jsx(PopoverContent, {
        align: 'end',
        side: 'top',
        sideOffset: 8,
        'aria-label': 'Provider Usage',
        className: 'p-0',
        // Runtime plugins are not scanned by Tailwind; keep new geometry inline.
        style: {
          width: 360,
          maxWidth: 'calc(100vw - 24px)',
          '--popover-surface': 'var(--ui-bg-elevated)',
          background: 'var(--ui-bg-elevated)',
          border: '1px solid var(--ui-stroke-secondary)',
          borderRadius: 8,
          boxShadow: 'var(--shadow-md)',
        },
        children: jsx(ProviderDetails, {
          data,
          visibleIds,
          onVisibilityChange: visibility.setVisible,
          refreshMinutes,
          onRefreshMinutesChange: refreshInterval.set,
          onRefresh: () => { haptic('tap'); refresh.mutate() },
          refreshing: q.isFetching || refresh.isPending,
          onRestart: () => { haptic('tap'); restart.mutate() },
          restarting: restart.isPending,
          loading: q.isLoading,
          error: refresh.isError
            ? `Refresh failed. Try again.${backendHint(refresh.error, q.error)}`
            : q.isError
              ? `Could not load provider data. Try refreshing.${backendHint(q.error)}`
              : null,
        }),
      }),
    ],
  })
}


function Pane({ load, visibility, refreshInterval }) {
  const visibleIds = useSyncExternalStore(visibility.subscribe, visibility.getSnapshot)
  const refreshMinutes = useSyncExternalStore(refreshInterval.subscribe, refreshInterval.getSnapshot)
  const q = useSummary(load, refreshMinutes)
  const { refresh, restart } = useProviderActions(load)
  if (q.isLoading) {
    return jsx('div', {
      className: 'p-3 text-[0.75rem] text-(--ui-text-tertiary)',
      children: 'Loading balances…',
    })
  }
  // The pane renders the same card as the statusbar popup; only the container differs.
  return jsx(ProviderDetails, {
    variant: 'pane',
    data: q.data,
    visibleIds,
    onVisibilityChange: visibility.setVisible,
    refreshMinutes,
    onRefreshMinutesChange: refreshInterval.set,
    onRefresh: () => { haptic('tap'); refresh.mutate() },
    refreshing: q.isFetching || refresh.isPending,
    onRestart: () => { haptic('tap'); restart.mutate() },
    restarting: restart.isPending,
    loading: q.isLoading,
    error: refresh.isError
      ? `Refresh failed. Try again.${backendHint(refresh.error, q.error)}`
      : q.isError
        ? `Could not load provider data. Try refreshing.${backendHint(q.error)}`
        : null,
  })
}

export default {
  id: ID, // must match the folder name
  name: 'Hermes Provider Usage Plugin',
  defaultEnabled: true,
  register(ctx) {
    const load = (path, opts) => ctx.rest(path, opts)
    // Registration scopes shared state to this plugin instance; storage survives reloads.
    const visibility = createProviderVisibility(ctx.storage)
    const refreshInterval = createRefreshInterval(ctx.storage)

    ctx.register({
      id: 'pane',
      area: PANES_AREA,
      title: 'provider balance',
      data: { placement: 'right', width: '320px' },
      render: () => jsx(Pane, { load, visibility, refreshInterval }),
    })

    ctx.register({
      id: 'chip',
      area: STATUSBAR_AREAS.right,
      order: 130,
      render: () => jsx(Chip, { load, visibility, refreshInterval }),
    })

    ctx.register({
      id: 'refresh',
      area: PALETTE_AREA,
      data: {
        id: 'provider-balance.refresh',
        label: 'Refresh provider balances',
        keywords: ['provider', 'balance', 'credits', 'usage'],
        run: () => {
          load('/refresh', { method: 'POST' })
            .then(() => {
              queryClient.invalidateQueries({ queryKey: QK })
              host.notify({ kind: 'info', message: 'Provider balances refreshed' })
            })
            .catch(err => host.notify({ kind: 'error', message: `Refresh failed. Try again.${backendHint(err)}` }))
        },
      },
    })
  },
}
