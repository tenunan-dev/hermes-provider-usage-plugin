/**
 * provider-balance — Hermes desktop plugin.
 * Statusbar chip: combined remaining balance/credits across providers.
 * Pane: per-provider breakdown with balances and rate-limit windows.
 * Backend: ../dashboard/plugin_api.py (→ /api/plugins/provider-balance/*).
 */
import {
  cn, haptic, host, queryClient,
  useQuery, useQueryClient, useMutation,
  Popover, PopoverContent, PopoverTrigger,
  STATUSBAR_AREAS, PANES_AREA, PALETTE_AREA,
} from '@hermes/plugin-sdk'
import { useSyncExternalStore } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'provider-balance'
const QK = ['provider-balance', 'summary']
const VISIBLE_PROVIDERS_KEY = 'visibleProviderIds'
// Keep the selectable IDs aligned with backend ORDER, even when data is unavailable.
const PROVIDERS = [
  { id: 'nous', label: 'Nous Portal' },
  { id: 'claude', label: 'Claude' },
  { id: 'codex', label: 'Codex' },
  { id: 'opencode', label: 'OpenCode' },
  { id: 'commandcode', label: 'CommandCode' },
  { id: 'openrouter', label: 'OpenRouter' },
  { id: 'deepseek', label: 'DeepSeek' },
]
const PROVIDER_IDS = PROVIDERS.map(p => p.id)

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

function fmt(v, unit) {
  if (v === null || v === undefined) return '—'
  if (unit === '%') return `${Math.round(v)}%`
  if (unit === 'credits') return `${Number(v).toFixed(2)}cr`
  return `$${Number(v).toFixed(2)}`
}

function useSummary(load) {
  return useQuery({
    queryKey: QK,
    queryFn: () => load('/summary'),
    refetchInterval: 120_000,
  })
}

function displayValue(p) {
  if (!p.ok || !Number.isFinite(p.value)) return `Unavailable${p.unit ? ` · ${p.unit}` : ''}`
  if (p.unit === '%') return `${Math.round(p.value)}% used`
  if (p.unit === 'credits') return `${Number(p.value).toFixed(2)} credits`
  if (p.unit === 'USD') return `$${Number(p.value).toFixed(2)} USD`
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

function providerStatus(p) {
  if (!p.ok || p.error) return { color: 'var(--ui-danger, var(--dt-destructive))', label: 'Unavailable' }
  if (p.limit_reached) return { color: 'var(--ui-danger, var(--dt-destructive))', label: 'Rate limit reached' }
  const windows = [usagePercent(p), p.weekly_usage_percent].filter(Number.isFinite)
  if (windows.length) {
    const highest = Math.max(...windows)
    return { color: usageColor(highest), label: highest >= 90 ? 'High usage' : highest >= 60 ? 'Moderate usage' : 'Low usage' }
  }
  if (Number.isFinite(p.value)) {
    return p.kind === 'balance' && p.value <= 0
      ? { color: 'var(--ui-danger, var(--dt-destructive))', label: 'Balance depleted' }
      : { color: 'var(--ui-success)', label: 'Healthy' }
  }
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

function ProviderMetadata({ p }) {
  const entries = [
    ['Next reset', formatDate(p.next_reset_at)],
    ['Weekly reset', formatDate(p.weekly_reset_at)],
    ['Plan', typeof p.plan === 'string' ? p.plan.trim() : null],
    ['Renews', formatDate(p.renewal_at)],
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
        'aria-valuetext': `${Math.round(value)}% used`,
        style: { height: 5, overflow: 'hidden', borderRadius: 999, background: 'var(--ui-stroke-tertiary)' },
        children: jsx('div', {
          style: { height: '100%', borderRadius: 'inherit', background: usageColor(value), width: `${percent}%` },
        }),
      }),
      jsx('span', { style: { textAlign: 'right', fontVariantNumeric: 'tabular-nums' }, children: `${Math.round(value)}% used` }),
    ],
  })
}

// Provider failures can contain raw API responses. Only render safe, local copy.
function providerError(error) {
  const message = String(error || '')
  if (/expired/i.test(message)) return 'Session expired. Sign in to the provider again, then refresh.'
  if (/no .*key|no .*token|no .*auth\.json|401|403/i.test(message)) {
    return 'Authentication unavailable. Check the provider sign-in or API key, then refresh.'
  }
  if (/429|rate.limit/i.test(message)) return 'Rate limit reached. Wait a moment, then refresh.'
  if (/timeout|timed out/i.test(message)) return 'Provider timed out. Try refreshing.'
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
  return [...totals].map(([unit, value]) => displayValue({ ok: true, unit, value })).join(' + ') || 'Unavailable'
}

function ProviderDetailRow({ p }) {
  const percent = usagePercent(p)
  const status = providerStatus(p)
  const failed = !p.ok || p.error
  const showDetail = p.primary_usage_percent === undefined
    || (p.kind === 'balance' && !p.plan && !p.renewal_at)
    || (p.id === 'opencode' && /monthly/.test(p.detail || ''))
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
            children: displayValue(p),
          }),
        ],
      }),
      jsx(UsageBar, { provider: p.label, label: '5-hour', value: percent }),
      jsx(UsageBar, { provider: p.label, label: 'Weekly', value: failed ? null : p.weekly_usage_percent }),
      failed ? jsx('div', {
        className: 'text-[0.6875rem] leading-snug',
        style: { color: 'var(--ui-danger, var(--dt-destructive))', overflowWrap: 'anywhere' },
        children: providerError(p.error),
      }) : jsxs('div', {
        style: { display: 'flex', flexDirection: 'column', gap: 4 },
        children: [
          // Keep legacy details and balance/cap information without repeating metadata.
          p.detail && showDetail ? jsx('div', {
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

function ProviderDetails({ data, visibleIds, onVisibilityChange, onRefresh, refreshing, loading, error }) {
  const providers = visibleProviders(data, visibleIds)
  const usage = providers.filter(p => p.kind === 'usage')
  const failed = providers.filter(p => !p.ok).length
  return jsxs('div', {
    className: 'p-3 text-[0.75rem]',
    style: { maxHeight: 'min(560px, var(--radix-popover-content-available-height, 70vh))', overflowY: 'auto' },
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
      jsx(ProviderSettings, { visibleIds, onVisibilityChange }),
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
      jsx('div', {
        className: 'mt-2 border-t border-(--ui-stroke-secondary) pt-2 text-[0.625rem] text-(--ui-text-quaternary)',
        children: 'Refreshes every 2 minutes · Esc or click outside to close',
      }),
    ],
  })
}

function Chip({ load, visibility }) {
  const visibleIds = useSyncExternalStore(visibility.subscribe, visibility.getSnapshot)
  const q = useSummary(load)
  const data = q.data
  const label = !visibleIds.length ? 'Σ No providers' : data ? `Σ ${balanceSummary(visibleProviders(data, visibleIds))}` : q.isError ? 'Σ Unavailable' : 'Σ …'
  const refresh = useMutation({
    mutationFn: () => load('/refresh', { method: 'POST' }),
    onSuccess: result => queryClient.setQueryData(QK, result),
  })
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
          onRefresh: () => { haptic('tap'); refresh.mutate() },
          refreshing: q.isFetching || refresh.isPending,
          loading: q.isLoading,
          error: refresh.isError ? 'Refresh failed. Try again.' : q.isError ? 'Could not load provider data. Try refreshing.' : null,
        }),
      }),
    ],
  })
}


function ProviderRow({ p }) {
  return jsxs('div', {
    className: 'flex items-center justify-between gap-2 py-1',
    children: [
      jsxs('div', {
        className: 'flex min-w-0 flex-col',
        children: [
          jsx('div', { className: 'text-[0.75rem] font-medium', children: p.label }),
          jsx('div', {
            className: 'truncate text-[0.625rem] text-(--ui-text-quaternary)',
            children: !p.ok || p.error ? providerError(p.error) : (p.detail || p.kind),
          }),
        ],
      }),
      jsx('div', {
        className: cn(
          'shrink-0 text-[0.75rem] tabular-nums',
          !p.ok ? 'text-(--ui-text-quaternary)' : 'text-foreground'
        ),
        children: p.ok ? fmt(p.value, p.unit) : '—',
      }),
    ],
  })
}

function Pane({ load, visibility }) {
  const visibleIds = useSyncExternalStore(visibility.subscribe, visibility.getSnapshot)
  const q = useSummary(load)
  const qc = useQueryClient()
  if (q.isLoading) {
    return jsx('div', {
      className: 'p-3 text-[0.75rem] text-(--ui-text-tertiary)',
      children: 'Loading balances…',
    })
  }
  if (q.isError) {
    return jsx('div', {
      className: 'p-3 text-[0.75rem]',
      children: 'Could not load provider data. Try refreshing from the command palette.',
    })
  }
  const providers = visibleProviders(q.data, visibleIds)
  return jsx('div', {
    className: 'flex h-full flex-col gap-1 overflow-auto p-3 text-sm',
    children: jsxs('div', {
      children: [
        jsxs('div', {
          className: 'mb-1 flex items-center justify-between',
          children: [
            jsx('div', {
              className: 'text-[0.625rem] uppercase tracking-wide text-(--ui-text-quaternary)',
              children: 'Providers',
            }),
            jsx('button', {
              type: 'button',
              className: 'text-[0.625rem] text-(--ui-text-tertiary) hover:text-foreground',
              onClick: () => {
                load('/refresh', { method: 'POST' })
                  .then(() => qc.invalidateQueries({ queryKey: QK }))
                  .catch(() => host.notify({ kind: 'error', message: 'Refresh failed. Try again.' }))
              },
              children: 'refresh',
            }),
          ],
        }),
        ...providers.map(p => jsx(ProviderRow, { p }, p.id)),
        !visibleIds.length ? jsx('div', {
          role: 'status',
          className: 'py-2.5 text-[0.75rem] text-(--ui-text-secondary)',
          children: 'All providers are hidden. Open the statusbar provider card to show them.',
        }) : null,
        jsxs('div', {
          className: 'mt-2 flex justify-between border-t border-(--ui-stroke-secondary) pt-2',
          children: [
            jsx('span', {
              className: 'text-[0.75rem] text-(--ui-text-tertiary)',
              children: 'Combined balance',
            }),
            jsx('span', {
              className: 'text-[0.75rem] tabular-nums',
              children: visibleIds.length ? balanceSummary(providers) : 'No providers selected',
            }),
          ],
        }),
      ],
    }),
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

    ctx.register({
      id: 'pane',
      area: PANES_AREA,
      title: 'provider balance',
      data: { placement: 'right', width: '237px' },
      render: () => jsx(Pane, { load, visibility }),
    })

    ctx.register({
      id: 'chip',
      area: STATUSBAR_AREAS.right,
      order: 130,
      render: () => jsx(Chip, { load, visibility }),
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
            .catch(() => host.notify({ kind: 'error', message: 'Refresh failed. Try again.' }))
        },
      },
    })
  },
}
