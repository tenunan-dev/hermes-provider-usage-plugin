/**
 * provider-balance — Hermes desktop plugin.
 * Statusbar chip: combined remaining balance/credits across providers.
 * Pane: per-provider breakdown with balances and rate-limit windows.
 * Backend: ../dashboard/plugin_api.py (→ /api/plugins/provider-balance/*).
 */
import {
  cn, haptic, host, queryClient,
  useQuery, useQueryClient,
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
  if (!p.ok || p.value === null || p.value === undefined) return 'Unavailable'
  if (p.unit === '%') return `${Math.round(p.value)}%`
  if (p.unit === 'credits') return `${Number(p.value).toFixed(2)} credits`
  if (p.unit === 'USD') return `$${Number(p.value).toFixed(2)} USD`
  return `${p.value} ${p.unit || ''}`.trim()
}

function usagePercent(p) {
  if (!p.ok || p.unit !== '%' || typeof p.value !== 'number') return null
  return Math.max(0, Math.min(100, p.value))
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
            className: 'truncate text-[0.75rem] font-medium text-(--ui-text-secondary)',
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
            className: 'h-1.5 overflow-hidden rounded-full bg-(--ui-bg-quaternary)',
            children: jsx('div', {
              className: 'h-full rounded-full bg-(--ui-accent) transition-[width]',
              style: { width: `${percent}%` },
            }),
          })
        : null,
      jsx('div', {
        className: 'text-[0.625rem] leading-snug text-(--ui-text-quaternary)',
        children: p.error ? String(p.error) : (p.detail || `${p.kind} · ${p.unit || 'unit unavailable'}`),
      }),
    ],
  })
}

function ProviderDetails({ data, onRefresh, refreshing }) {
  const providers = data?.providers ?? []
  return jsxs('div', {
    className: 'w-[370px] max-w-[calc(100vw-24px)] rounded-lg border border-(--ui-stroke-secondary) bg-(--ui-bg-elevated) p-4 shadow-xl',
    children: [
      jsxs('div', {
        className: 'mb-2 flex items-start justify-between gap-4',
        children: [
          jsxs('div', {
            children: [
              jsx('div', { className: 'text-[0.9rem] font-medium text-(--ui-accent)', children: 'Provider Usage' }),
              jsx('div', { className: 'mt-0.5 text-[0.625rem] text-(--ui-text-quaternary)', children: 'Balances and rate-limit windows' }),
            ],
          }),
          jsx('button', {
            type: 'button',
            className: 'shrink-0 rounded px-1.5 py-0.5 text-[0.625rem] text-(--ui-text-tertiary) transition-colors hover:bg-(--chrome-action-hover) hover:text-foreground',
            onClick: onRefresh,
            children: refreshing ? 'refreshing…' : 'refresh',
          }),
        ],
      }),
      providers.length
        ? providers.map(p => jsx(ProviderDetailRow, { p }, p.id))
        : jsx('div', { className: 'py-4 text-[0.75rem] text-(--ui-text-tertiary)', children: 'Loading provider data…' }),
      jsx('div', {
        className: 'mt-2 border-t border-(--ui-stroke-secondary) pt-2 text-[0.625rem] text-(--ui-text-quaternary)',
        children: 'Click outside to close · data refreshes every 2 minutes',
      }),
    ],
  })
}

function Chip({ load }) {
  const q = useSummary(load)
  const data = q.data
  const total = data?.combined_balance
  const label = total !== undefined && total !== null ? `Σ $${Number(total).toFixed(2)}` : 'Σ …'
  const refresh = () => {
    haptic('tap')
    load('/refresh', { method: 'POST' })
      .then(() => queryClient.invalidateQueries({ queryKey: QK }))
      .catch(() => {})
  }
  return jsx(Popover, {
    children: [
      jsx(PopoverTrigger, {
        asChild: true,
        children: jsx('button', {
          className: cn(
            'inline-flex h-full items-center gap-1 px-1.5 text-[0.6875rem] transition-colors',
            'text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground'
          ),
          type: 'button',
          title: 'Open provider usage details',
          children: label,
        }),
      }),
      jsx(PopoverContent, {
        align: 'end',
        side: 'top',
        sideOffset: 8,
        className: 'w-auto border-0 bg-transparent p-0 shadow-none',
        children: jsx(ProviderDetails, { data, onRefresh: refresh, refreshing: q.isFetching }),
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
            children: p.error ? String(p.error).slice(0, 80) : (p.detail || p.kind),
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
      children: `Error: ${String(q.error).slice(0, 120)}`,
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
                  .catch(() => {})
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
              children: fmt(q.data?.combined_balance, 'USD'),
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
            .catch(e => host.notify({ kind: 'error', message: `Refresh failed: ${String(e).slice(0, 100)}` }))
        },
      },
    })
  },
}
