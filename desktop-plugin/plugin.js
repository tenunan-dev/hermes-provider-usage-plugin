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
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'provider-balance'
const QK = ['provider-balance', 'summary']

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
  if (!p.ok || !Number.isFinite(p.value)) return 'Unavailable'
  if (p.unit === '%') return `${Math.round(p.value)}% used`
  if (p.unit === 'credits') return `${Number(p.value).toFixed(2)} credits`
  if (p.unit === 'USD') return `$${Number(p.value).toFixed(2)} USD`
  return `${p.value} ${p.unit || ''}`.trim()
}

function usagePercent(p) {
  if (!p.ok || p.unit !== '%' || !Number.isFinite(p.value)) return null
  return Math.max(0, Math.min(100, p.value))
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
  return jsxs('div', {
    className: 'flex flex-col gap-1.5 border-b border-(--ui-stroke-tertiary) py-2.5 last:border-b-0',
    children: [
      jsxs('div', {
        className: 'flex items-baseline justify-between gap-3',
        children: [
          jsx('span', {
            className: 'min-w-0 text-[0.75rem] font-medium text-(--ui-text-secondary)',
            style: { overflowWrap: 'anywhere' },
            children: p.label,
          }),
          jsx('span', {
            className: cn(
              'shrink-0 text-[0.75rem] font-medium tabular-nums',
              p.ok ? 'text-(--ui-accent)' : 'text-(--ui-text-tertiary)'
            ),
            children: displayValue(p),
          }),
        ],
      }),
      percent !== null
        ? jsx('div', {
            role: 'progressbar',
            'aria-label': `${p.label} usage`,
            'aria-valuemin': 0,
            'aria-valuemax': 100,
            'aria-valuenow': percent,
            'aria-valuetext': displayValue(p),
            style: { height: 6, overflow: 'hidden', borderRadius: 999, background: 'var(--ui-stroke-tertiary)' },
            children: jsx('div', {
              style: { height: '100%', borderRadius: 'inherit', background: 'var(--ui-accent)', width: `${percent}%` },
            }),
          })
        : null,
      jsx('div', {
        className: 'text-[0.6875rem] leading-snug text-(--ui-text-secondary)',
        style: { overflowWrap: 'anywhere' },
        children: !p.ok || p.error
          ? `Error: ${providerError(p.error)}`
          : (p.detail || `${p.kind === 'usage' ? 'Usage' : 'Remaining balance'} · ${p.unit || 'unit unavailable'}`),
      }),
    ],
  })
}

function ProviderDetails({ data, onRefresh, refreshing, loading, error }) {
  const providers = data?.providers ?? []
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
      data ? jsxs('div', {
        className: 'border-b border-(--ui-stroke-secondary) py-2.5',
        children: [
          jsx('div', { className: 'text-muted-foreground', children: 'Combined balance' }),
          jsx('div', { className: 'font-medium tabular-nums text-foreground', children: balanceSummary(providers) }),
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
            children: loading ? 'Loading provider data…' : 'No provider data available.',
          }) : null,
      jsx('div', {
        className: 'mt-2 border-t border-(--ui-stroke-secondary) pt-2 text-[0.625rem] text-(--ui-text-quaternary)',
        children: 'Refreshes every 2 minutes · Esc or click outside to close',
      }),
    ],
  })
}

function Chip({ load }) {
  const q = useSummary(load)
  const data = q.data
  const label = data ? `Σ ${balanceSummary(data.providers ?? [])}` : q.isError ? 'Σ Unavailable' : 'Σ …'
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
          boxShadow: '0 8px 28px rgb(0 0 0 / 0.3)',
        },
        children: jsx(ProviderDetails, {
          data,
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

function Pane({ load }) {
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
  const providers = q.data?.providers ?? []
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
        jsxs('div', {
          className: 'mt-2 flex justify-between border-t border-(--ui-stroke-secondary) pt-2',
          children: [
            jsx('span', {
              className: 'text-[0.75rem] text-(--ui-text-tertiary)',
              children: 'Combined balance',
            }),
            jsx('span', {
              className: 'text-[0.75rem] tabular-nums',
              children: balanceSummary(providers),
            }),
          ],
        }),
      ],
    }),
  })
}

export default {
  id: ID, // must match the folder name
  name: 'Provider Balance',
  defaultEnabled: true,
  register(ctx) {
    const load = (path, opts) => ctx.rest(path, opts)

    ctx.register({
      id: 'pane',
      area: PANES_AREA,
      title: 'provider balance',
      data: { placement: 'right', width: '237px' },
      render: () => jsx(Pane, { load }),
    })

    ctx.register({
      id: 'chip',
      area: STATUSBAR_AREAS.right,
      order: 130,
      render: () => jsx(Chip, { load }),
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
