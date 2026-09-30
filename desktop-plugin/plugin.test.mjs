import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { createContext, SourceTextModule, SyntheticModule } from 'node:vm'

const source = await readFile(new URL('./plugin.js', import.meta.url), 'utf8')
const ids = ['nous', 'codex', 'claude', 'zai', 'opencode', 'commandcode', 'deepseek', 'openrouter', 'ilmu']
const labels = ['Nous Portal', 'Codex', 'Claude', 'Z.ai / GLM', 'OpenCode', 'CommandCode', 'DeepSeek', 'OpenRouter', 'ILMU']
const providers = ids.map((id, index) => ({
  id, label: labels[index], ok: true,
  kind: [1, 2, 4, 8].includes(index) ? 'usage' : 'balance',
  unit: [1, 2, 4, 8].includes(index) ? '%' : [0, 5].includes(index) ? 'credits' : 'USD',
  value: 10, plan: 'Fixture plan', next_reset_at: '2026-09-14T00:00:00Z',
}))
// ILMU under its contract: the MYR wallet is the headline, the monthly plan cycle the
// only window beneath it — no primary (5-hour) window is published.
providers[8] = { ...providers[8], unit: 'MYR', value: 8.25, monthly_usage_percent: 25,
  monthly_reset_at: '2026-10-12T16:53:13.605255Z' }

// Exercise the uncompiled ESM through its public contributions with host shims.
// React's subscription hook reads snapshots; notifications are tracked separately.
async function mount(storage = new Map(), query = { data: { providers } }, options = {}) {
  const context = createContext({})
  const subscriptions = new Map()
  const mutations = []
  let mutationIndex = 0
  let notifications = 0
  let renderingSurface
  const jsx = (type, props) => ({ type, props })
  const sdk = {
    cn: (...values) => values.join(' '), haptic() {}, host: { notify(notification) {
      notifications++
      options.notifications?.push(notification)
    } },
    queryClient: { setQueryData() {}, invalidateQueries(queryKey) { options.invalidations?.push(queryKey) } },
    useQuery: config => { options.queries?.push(config); return query }, useQueryClient: () => ({}), useMutation(config) {
      const state = options.mutationStates?.[mutationIndex++] || {}
      const mutation = {
        ...state,
        mutate: state.mutate || (() => Promise.resolve()
          .then(config.mutationFn)
          .then(result => { config.onSuccess?.(result); return result })
          .catch(error => { config.onError?.(error) })),
      }
      mutations.push({ config, mutation })
      return mutation
    },
    Popover: 'popover', PopoverContent: 'popover-content', PopoverTrigger: 'popover-trigger',
    STATUSBAR_AREAS: { right: 'statusBar.right' }, PANES_AREA: 'panes', PALETTE_AREA: 'palette',
  }
  const surfaces = {
    '@hermes/plugin-sdk': sdk,
    'react/jsx-runtime': { jsx, jsxs: jsx },
    react: { useSyncExternalStore(subscribe, getSnapshot) {
      if (!subscriptions.has(renderingSurface)) {
        subscriptions.set(renderingSurface, subscribe(() => { notifications++ }))
      }
      return getSnapshot()
    } },
  }
  const module = new SourceTextModule(source, { context })
  await module.link(specifier => {
    assert.ok(Object.hasOwn(surfaces, specifier), `Disallowed import: ${specifier}`)
    const exports = surfaces[specifier]
    return new SyntheticModule(Object.keys(exports), function () {
      for (const [name, value] of Object.entries(exports)) this.setExport(name, value)
    }, { context })
  })
  await module.evaluate()
  const plugin = module.namespace.default
  assert.equal(plugin.id, 'provider-balance')
  assert.equal(plugin.name, 'Hermes Provider Usage Plugin')
  const contributions = new Map()
  plugin.register({
    storage: {
      get: (key, fallback) => storage.has(key) ? structuredClone(storage.get(key)) : fallback,
      set: (key, value) => storage.set(key, structuredClone(value)),
    },
    rest(...args) {
      if (options.load) return options.load(...args)
      throw new Error('Visibility must not call the backend')
    },
    register: item => contributions.set(item.id, item),
  })
  function expand(node) {
    if (Array.isArray(node)) return node.flatMap(expand)
    if (!node || typeof node !== 'object') return [node]
    if (typeof node.type === 'function') return expand(node.type(node.props))
    return [{ ...node, children: expand(node.props.children) }]
  }
  const render = id => {
    renderingSurface = id
    return expand(contributions.get(id).render())
  }
  return { render, mutations, get notifications() { return notifications }, unmount() {
    subscriptions.forEach(unsubscribe => unsubscribe())
    subscriptions.clear()
  } }
}

function nodes(tree) {
  return tree.flatMap(node => node && typeof node === 'object' ? [node, ...nodes(node.children)] : [])
}
function text(tree) {
  return tree.map(node => node && typeof node === 'object' ? text(node.children) : node ?? '').join(' ')
}
const checkboxes = tree => nodes(tree).filter(node => node.type === 'input' && node.props.type === 'checkbox')
const radios = tree => nodes(tree).filter(node => node.type === 'input' && node.props.type === 'radio')
const dots = tree => nodes(tree).filter(node => node.type === 'span' && node.props.role === 'img')
const statuses = tree => dots(tree).map(node => node.props['aria-label'])
const progressbars = tree => nodes(tree)
  .filter(node => node.props.role === 'progressbar')
  .map(node => node.props['aria-label'])
// The statusbar chip's own label is the combined headline (its rows are the per-provider
// rows), so assert on that rather than on every "Unlimited" string in the card.
const headline = tree => nodes(tree)
  .map(node => node.props['aria-label'])
  .find(label => typeof label === 'string' && label.startsWith('Open provider usage details'))
// Each provider row's <dl> as {label: value}, so assertions can name the row.
const metadataRows = tree => nodes(tree).filter(node => node.type === 'dl').map(dl => {
  const pairs = {}
  let label = null
  for (const child of dl.children) {
    if (child.type === 'dt') label = Array.isArray(child.children) ? child.children.join(' ') : child.children
    else if (child.type === 'dd' && label) {
      pairs[label] = Array.isArray(child.children) ? child.children.join(' ') : child.children
    }
  }
  return pairs
})
const providerFigures = tree => nodes(tree)
  .filter(node => node.props.className === 'text-[0.75rem] font-medium tabular-nums')
  .map(node => text(node.children))
function toggle(app, index, checked) {
  checkboxes(app.render('chip'))[index].props.onChange({ target: { checked } })
}

test('all known providers default visible, with labeled native checkboxes', async () => {
  const app = await mount()
  const card = app.render('chip')
  assert.equal(checkboxes(card).length, ids.length)
  assert.ok(checkboxes(card).every(node => node.props.checked))
  assert.equal(nodes(card).filter(node => node.type === 'label').length, ids.length + 3)
  // ILMU publishes no primary window, so three of the four usage rows report one.
  assert.match(text(card), /Usage windows: 3 of 4 reporting/)
  assert.match(text(card), /20.00 credits \+ \$30.00 USD/)
  assert.match(text(card), /Next reset/)
  assert.match(text(card), /Fixture plan/)
  app.unmount()
})

test('refresh interval defaults to 2 minutes with matching footer and query interval', async () => {
  const queries = []
  const app = await mount(new Map(), { data: { providers } }, { queries })
  const card = app.render('chip')
  assert.deepEqual(radios(card).map(node => [node.props.value, node.props.checked]), [[2, true], [5, false], [10, false]])
  assert.equal(new Set(radios(card).map(node => node.props.name)).size, 1)
  assert.match(text(card), /Refreshes every 2 minutes/)
  assert.equal(queries.at(-1).refetchInterval, 120000)
  app.unmount()
})

test('refresh interval loads persisted choices and rejects malformed values without writing them back', async () => {
  const selected = await mount(new Map([['refreshMinutes', 5]]))
  const card = selected.render('chip')
  assert.deepEqual(radios(card).map(node => node.props.checked), [false, true, false])
  assert.match(text(card), /Refreshes every 5 minutes/)
  selected.unmount()

  for (const stored of [7, 'soon', null]) {
    const storage = new Map([['refreshMinutes', stored]])
    const app = await mount(storage)
    assert.deepEqual(radios(app.render('chip')).map(node => node.props.checked), [true, false, false])
    assert.equal(storage.get('refreshMinutes'), stored)
    app.unmount()
  }
})

test('changing refresh interval persists and updates the card, pane, and poll interval without remounting', async () => {
  const storage = new Map()
  const queries = []
  const app = await mount(storage, { data: { providers } }, { queries })
  for (const [index, minutes, interval] of [[1, 5, 300000], [2, 10, 600000], [0, 2, 120000]]) {
    const card = app.render('chip')
    radios(card)[index].props.onChange()
    assert.equal(storage.get('refreshMinutes'), minutes)
    const updatedCard = app.render('chip')
    const pane = app.render('pane')
    assert.deepEqual(radios(updatedCard).map(node => node.props.checked), [2, 5, 10].map(value => value === minutes))
    assert.match(text(updatedCard), new RegExp(`Refreshes every ${minutes} minutes`))
    assert.deepEqual(queries.slice(-2).map(config => config.refetchInterval), [interval, interval])
    assert.match(text(pane), /Combined balance/)
  }
  app.unmount()
})

test('hiding updates rows, usage counts, both balance headlines, and survives reload', async () => {
  const storage = new Map()
  const app = await mount(storage)
  app.render('pane')
  toggle(app, 1, false)
  toggle(app, 5, false)
  toggle(app, 7, false)
  const card = app.render('chip')
  const pane = app.render('pane')
  // Claude and OpenCode report a primary window; ILMU's only window is monthly.
  assert.match(text(card), /Usage windows: 2 of 3 reporting/)
  assert.match(text(card), /10.00 credits \+ \$20.00 USD/)
  assert.match(text(pane), /10.00 credits \+ \$20.00 USD/)
  for (const label of ['Codex', 'CommandCode', 'OpenRouter']) {
    // Hidden names remain only in the configuration labels, never in data rows —
    // on either surface (the pane mirrors the card, settings row included).
    assert.equal(text(card).split(label).length - 1, 1)
    assert.equal(text(pane).split(label).length - 1, 1)
  }
  assert.equal(app.notifications, 6) // Both mounted surfaces receive each change.
  app.unmount()
  const reloaded = await mount(storage)
  assert.deepEqual(checkboxes(reloaded.render('chip')).map(node => node.props.checked),
    [true, false, true, true, true, false, true, false, true])
  reloaded.unmount()
})

test('validates stored IDs, removes duplicates, and recovers malformed settings', async () => {
  for (const stored of [null, true, 'codex', {}, 42]) {
    const app = await mount(new Map([['visibleProviderIds', stored]]))
    assert.ok(checkboxes(app.render('chip')).every(node => node.props.checked))
    app.unmount()
  }
  const storage = new Map([['visibleProviderIds', ['codex', 'codex', 'unknown', 42, null]]])
  const app = await mount(storage)
  assert.deepEqual(checkboxes(app.render('chip')).map(node => node.props.checked),
    [false, true, false, false, false, false, false, false, false])
  toggle(app, 0, true)
  assert.deepEqual(storage.get('visibleProviderIds'), ['nous', 'codex'])
  app.unmount()
})

test('all-hidden state persists and controls remain usable without provider data', async () => {
  const storage = new Map()
  const app = await mount(storage)
  ids.forEach((id, index) => toggle(app, index, false))
  assert.match(text(app.render('chip')), /Usage windows: 0 of 0 reporting/)
  assert.match(text(app.render('pane')), /All providers are hidden/)
  assert.deepEqual(storage.get('visibleProviderIds'), [])
  app.unmount()
  for (const query of [{ isLoading: true }, { isError: true }]) {
    const reloaded = await mount(storage, query)
    // Settings moved to the card's bottom (owner): with every provider hidden the
    // provider fieldset is not rendered, so re-show one through a fresh mount instead.
    const first = await mount(storage, query)
    toggle(first, 6, true)
    assert.equal(checkboxes(first.render('chip'))[6].props.checked, true)
    toggle(first, 6, false)
    first.unmount()
    reloaded.unmount()
  }
})

test('zero balance is red unless the plan is explicitly free', async () => {
  // Plan strings are synthetic: they pin the free/trial/none matcher, including
  // the "freemium"/"nonexpiring"-style names that must NOT count as free.
  const providers = [
    { id: 'nous', label: 'Nous Portal', ok: true, kind: 'balance', unit: 'USD', value: 0, plan: 'Free' },
    { id: 'deepseek', label: 'DeepSeek', ok: true, kind: 'balance', unit: 'USD', value: 0 },
    { id: 'commandcode', label: 'CommandCode', ok: true, kind: 'balance', unit: 'credits', value: 0, plan: 'Trial' },
    { id: 'openrouter', label: 'OpenRouter', ok: true, kind: 'balance', unit: 'USD', value: 0, plan: 'Freemium Plus' },
    { id: 'claude', label: 'Claude', ok: true, kind: 'balance', unit: 'USD', value: 0, plan: '' },
    { id: 'codex', label: 'Codex', ok: true, kind: 'balance', unit: 'USD', value: 0, plan: 'FreeTier' },
    { id: 'opencode', label: 'OpenCode', ok: true, kind: 'balance', unit: 'USD', value: 0, plan: 'Free Plan' },
  ]
  const app = await mount(new Map(), { data: { providers } })
  const tree = app.render('chip')
  assert.deepEqual(statuses(tree),
    ['No credits', 'Balance depleted', 'No credits', 'Balance depleted', 'Balance depleted',
      'No credits', 'No credits'])
  assert.deepEqual(dots(tree).map(node => node.props.style.background), [
    'var(--ui-text-tertiary)', 'var(--ui-danger, var(--dt-destructive))',
    'var(--ui-text-tertiary)', 'var(--ui-danger, var(--dt-destructive))',
    'var(--ui-danger, var(--dt-destructive))',
    'var(--ui-text-tertiary)', 'var(--ui-text-tertiary)',
  ])
  app.unmount()
})

test('only balance providers use their detail as a missing-value headline', async () => {
  const providers = [
    { id: 'zai', label: 'Z.ai / GLM', ok: true, kind: 'balance', unit: 'USD', value: null,
      detail: 'Funded (PAYG) - balance not exposed by API', plan: null },
    { id: 'claude', label: 'Claude', ok: true, kind: 'usage', unit: '%', value: null,
      detail: '5-hour window unavailable', plan: null },
  ]
  const app = await mount(new Map(), { data: { providers } })
  const card = app.render('chip')
  assert.deepEqual(providerFigures(card), ['Funded (PAYG) - balance not exposed by API', '—'])
  // Plan absent is not a fact: with no plan, the whole metadata grid collapses.
  assert.deepEqual(metadataRows(card), [])
  app.unmount()
})

test('only successfully read providers receive the no-plan fallback', async () => {
  const failed = await mount(new Map(), { data: { providers: [
    { id: 'codex', label: 'Codex', ok: false, error: 'provider request failed (HTTP 401)',
      kind: 'usage', unit: '%', value: null, plan: null },
  ] } })
  assert.deepEqual(metadataRows(failed.render('chip')), [])
  failed.unmount()

  const healthy = await mount(new Map(), { data: { providers: [
    { id: 'codex', label: 'Codex', ok: true, kind: 'usage', unit: '%', value: null, plan: null },
  ] } })
  // plan: null renders no Plan row at all — the grid collapses, so nothing else follows.
  assert.deepEqual(metadataRows(healthy.render('chip')), [])
  healthy.unmount()
})

test('a provider that states plan-absence itself renders that Plan row', async () => {
  // Z.ai reports "no coding plan" on its own quota route for a PAYG account, so the
  // adapter publishes it as a fact (ZAI_NO_PLAN). The card must show it, not hide it:
  // planless-by-payload providers stay silent, planless-by-statement ones speak.
  const app = await mount(new Map(), { data: { providers: [
    { id: 'zai', label: 'Z.ai / GLM', ok: true, kind: 'balance', unit: 'USD', value: null,
      plan: 'No coding plan (PAYG only)', detail: 'Funded (PAYG) - balance not exposed by API' },
  ] } })
  const rows = metadataRows(app.render('chip'))
  assert.deepEqual(rows, [{ Plan: 'No coding plan (PAYG only)' }])
  app.unmount()
})

test('an empty balance outranks a healthy usage window', async () => {
  // CommandCode is the only provider reporting both a balance and usage windows,
  // so a zero balance must not be masked by its (healthy) window percentages.
  // Precedence pinned at both edges: a reached limit beats a healthy balance, and
  // a free plan's zero balance beats healthy windows.
  const providers = [
    { id: 'commandcode', label: 'CommandCode', ok: true, kind: 'balance', unit: 'credits', value: 0,
      plan: null, limit_reached: false, primary_usage_percent: 0, weekly_usage_percent: 0.07 },
    { id: 'claude', label: 'Claude', ok: true, kind: 'usage', unit: '%', value: 12,
      limit_reached: false, primary_usage_percent: 12, weekly_usage_percent: 20 },
    { id: 'codex', label: 'Codex', ok: true, kind: 'usage', unit: '%', value: 100,
      plan: 'plus', limit_reached: true, primary_usage_percent: 100, weekly_usage_percent: 73 },
    { id: 'nous', label: 'Nous Portal', ok: true, kind: 'balance', unit: 'USD', value: 0,
      plan: 'Free', limit_reached: false, primary_usage_percent: 12, weekly_usage_percent: 20 },
    { id: 'deepseek', label: 'DeepSeek', ok: true, kind: 'balance', unit: 'USD', value: 0,
      plan: null, limit_reached: true, primary_usage_percent: 0, weekly_usage_percent: 0.07 },
  ]
  const app = await mount(new Map(), { data: { providers } })
  assert.deepEqual(statuses(app.render('chip')),
    ['Balance depleted', 'Low usage', 'Rate limit reached', 'No credits', 'Rate limit reached'])
  app.unmount()
})

test('hiding every balance provider does not read as an error', async () => {
  const providers = [
    { id: 'claude', label: 'Claude', ok: true, kind: 'usage', unit: '%', value: 12,
      limit_reached: false, primary_usage_percent: 12, weekly_usage_percent: 20 },
  ]
  const app = await mount(new Map(), { data: { providers } })
  const card = app.render('chip')
  assert.match(text(card), /No balance providers/)
  assert.ok(!text(card).includes('Unavailable'))
  assert.match(text(app.render('pane')), /No balance providers/)
  app.unmount()

  // The same headline must still report a real failure, and must not claim a clean
  // state when the backend returned no rows at all.
  for (const rows of [
    [{ id: 'deepseek', label: 'DeepSeek', ok: false, error: 'no API key', kind: 'balance', unit: 'USD', value: null }],
    [],
  ]) {
    const mounted = await mount(new Map(), { data: { providers: rows } })
    assert.match(text(mounted.render('chip')), /Unavailable/)
    assert.ok(!text(mounted.render('chip')).includes('No balance providers'))
    mounted.unmount()
  }
})

test('configured window limits do not render as a reached rate limit', async () => {
  // Live CommandCode shape: limited=true while neither window reports exceeded.
  // The flag must not colour the row, and a real limit must not be masked by low usage.
  const providers = [
    { id: 'commandcode', label: 'CommandCode', ok: true, kind: 'balance', unit: 'credits', value: 0.3,
      plan: null, limit_reached: false, primary_usage_percent: 0, weekly_usage_percent: 0.07 },
    { id: 'opencode', label: 'OpenCode', ok: true, kind: 'usage', unit: '%', value: 12,
      limit_reached: true, primary_usage_percent: 12, weekly_usage_percent: 20 },
    { id: 'codex', label: 'Codex', ok: true, kind: 'usage', unit: '%', value: 100,
      plan: 'plus', limit_reached: true, primary_usage_percent: 100, weekly_usage_percent: 73 },
  ]
  const app = await mount(new Map(), { data: { providers } })
  assert.deepEqual(statuses(app.render('chip')),
    ['Low usage', 'Rate limit reached', 'Rate limit reached'])
  app.unmount()
})

test('monthly windows render only where a provider publishes one', async () => {
  const providers = [
    { id: 'commandcode', label: 'CommandCode', ok: true, kind: 'balance', unit: 'credits', value: 0.2,
      limit_reached: false, primary_usage_percent: 0, weekly_usage_percent: 0.5, monthly_usage_percent: 99.7,
      monthly_reset_at: '2026-09-21T15:33:47Z', renewal_at: '2026-09-21T15:33:47Z' },
    { id: 'opencode', label: 'OpenCode', ok: true, kind: 'usage', unit: '%', value: 40,
      limit_reached: false, primary_usage_percent: 12, weekly_usage_percent: 20, monthly_usage_percent: 40,
      monthly_reset_at: '2026-10-01' },
    { id: 'claude', label: 'Claude', ok: true, kind: 'usage', unit: '%', value: 12, plan: 'max',
      limit_reached: false, primary_usage_percent: 12, weekly_usage_percent: 20 },
    // Same instant as renews, written in the other shape: still one row.
    { id: 'codex', label: 'Codex', ok: true, kind: 'usage', unit: '%', value: 12, plan: 'plus',
      limit_reached: false, primary_usage_percent: 12, monthly_reset_at: '2026-10-01',
      renewal_at: '2026-10-01T00:00:00Z' },
    // One second apart is a different instant, and must keep both rows.
    { id: 'deepseek', label: 'DeepSeek', ok: true, kind: 'balance', unit: 'USD', value: 12,
      limit_reached: false, monthly_reset_at: '2026-11-05T07:00:00Z', renewal_at: '2026-11-05T07:00:01Z' },
    // Identical strings: one row.
    { id: 'nous', label: 'Nous Portal', ok: true, kind: 'balance', unit: 'USD', value: 12,
      limit_reached: false, monthly_reset_at: '2026-12-01', renewal_at: '2026-12-01' },
  ]
  const app = await mount(new Map(), { data: { providers } })
  const card = app.render('chip')
  assert.deepEqual(progressbars(card), [
    'CommandCode 5-hour usage', 'CommandCode weekly usage', 'CommandCode monthly usage',
    'OpenCode 5-hour usage', 'OpenCode weekly usage', 'OpenCode monthly usage',
    'Claude 5-hour usage', 'Claude weekly usage',
    'Codex 5-hour usage',
  ])
  // A nearly spent monthly allowance is a real reading, not an error state, and a
  // published reset date without a gauge leaves the balance row healthy.
  assert.deepEqual(statuses(card),
    ['High usage', 'Low usage', 'Low usage', 'Low usage', 'Healthy', 'Healthy'])
  // Dedup keys on the instant, and names which row survived.
  const rows = metadataRows(card)
  assert.equal(rows.length, 6)
  assert.equal(rows[0]['Monthly reset'], undefined)
  assert.match(rows[1]['Monthly reset'], /Oct 1, 2026/)
  assert.equal(rows[2]['Monthly reset'], undefined)
  assert.equal(rows[3]['Monthly reset'], undefined)
  assert.ok(rows[4]['Monthly reset'])
  assert.ok(rows[4]['Renews'])
  assert.equal(rows[5]['Monthly reset'], undefined)
  app.unmount()
})

test('ILMU leads with the MYR wallet and shows the subscription beneath it', async () => {
  // Backend contract: value is the PAYG credit in ringgit; the plan cycle is the
  // monthly window under the headline, with the tokens-left line as detail.
  const providers = [
    { id: 'ilmu', label: 'ILMU', ok: true, kind: 'usage', unit: 'MYR', value: 8.25,
      plan: 'Claw Starter', detail: '37.5M of 50M tokens left · resets 2026-10-12',
      limit_reached: false, monthly_usage_percent: 25,
      monthly_reset_at: '2026-10-12', renewal_at: '2026-10-12' },
  ]
  const app = await mount(new Map(), { data: { providers } })
  const card = app.render('chip')
  // The credit is the headline, in ringgit — never a $ figure.
  assert.deepEqual(providerFigures(card), ['RM 8.25'])
  // Monthly is the only bar: neither the 5-hour nor the weekly slot may wear the
  // plan figure under the wrong label.
  assert.deepEqual(progressbars(card), ['ILMU monthly usage'])
  // The subscription parts render beneath the headline.
  assert.match(text(card), /37\.5M of 50M tokens left · resets 2026-10-12/)
  const rows = metadataRows(card)
  assert.equal(rows.length, 1)
  assert.equal(rows[0]['Plan'], 'Claw Starter')
  assert.match(rows[0]['Renews'], /Oct 12, 2026/)
  // Vertical order: credit headline above the monthly bar, subscription parts below.
  const flat = nodes(card)
  const at = test => flat.findIndex(node => node && typeof node === 'object' && test(node))
  const figure = at(node => node.props.className === 'text-[0.75rem] font-medium tabular-nums')
  const bar = at(node => node.props['aria-label'] === 'ILMU monthly usage')
  const detail = at(node => Array.isArray(node.children)
    && node.children.includes('37.5M of 50M tokens left · resets 2026-10-12'))
  const plan = at(node => node.type === 'dt' && Array.isArray(node.children) && node.children.includes('Plan'))
  assert.ok(figure < bar && bar < detail && bar < plan, 'credit → monthly bar → subscription')
  app.unmount()
})

test('a failed ILMU wallet renders the plan percentage as the headline', async () => {
  // When the wallet route fails, the backend publishes the plan's monthly percentage
  // as the headline rather than inventing a credit figure.
  const providers = [
    { id: 'ilmu', label: 'ILMU', ok: true, kind: 'usage', unit: '%', value: 25,
      plan: 'Claw Starter', detail: '37.5M of 50M tokens left · resets 2026-10-12',
      limit_reached: false, monthly_usage_percent: 25,
      monthly_reset_at: '2026-10-12', renewal_at: '2026-10-12' },
  ]
  const app = await mount(new Map(), { data: { providers } })
  const card = app.render('chip')
  assert.deepEqual(providerFigures(card), ['25% used'])
  // No wallet was read, so no ringgit figure may appear anywhere in the row.
  assert.ok(!text(card).includes('RM'))
  // The subscription is still fully rendered beneath the fallback headline.
  assert.deepEqual(progressbars(card), ['ILMU monthly usage'])
  assert.match(text(card), /37\.5M of 50M tokens left/)
  app.unmount()
})

test('a free-sounding word inside a paid plan name does not exempt a zero balance', async () => {
  const providers = [
    { id: 'commandcode', label: 'CommandCode', ok: true, kind: 'balance', unit: 'credits', value: 0, plan: 'Post-Trial' },
    { id: 'nous', label: 'Nous Portal', ok: true, kind: 'balance', unit: 'USD', value: 0, plan: 'Free Tier' },
  ]
  const app = await mount(new Map(), { data: { providers } })
  assert.deepEqual(statuses(app.render('chip')), ['Balance depleted', 'No credits'])
  app.unmount()
})

test('a usage window outside 0-100 renders as its bound, never verbatim', async () => {
  const providers = [
    { id: 'openrouter', label: 'OpenRouter', ok: true, kind: 'balance', unit: 'USD', value: 5,
      limit_reached: false, primary_usage_percent: -20, monthly_usage_percent: 150 },
  ]
  const app = await mount(new Map(), { data: { providers } })
  const card = app.render('chip')
  const bars = nodes(card).filter(node => node.props.role === 'progressbar')
  assert.deepEqual(bars.map(node => node.props['aria-valuetext']), ['0% used', '100% used'])
  assert.deepEqual(bars.map(node => node.props['aria-valuenow']), [0, 100])
  assert.match(text(card), /100% used/)
  assert.ok(!text(card).includes('150'))
  app.unmount()
})

test('an unbounded account reads as unlimited, not as a failure', async () => {
  const providers = [
    { id: 'openrouter', label: 'OpenRouter', ok: true, kind: 'balance', unit: 'USD', value: null,
      unlimited: true, detail: 'used $10.17 (unlimited)' },
  ]
  const app = await mount(new Map(), { data: { providers } })
  const card = app.render('chip')
  assert.deepEqual(statuses(card), ['No limit set'])
  assert.match(headline(card), /Unlimited/)
  assert.match(text(card), /used \$10\.17 \(unlimited\)/)
  app.unmount()

  // An unbounded account must not mask a provider that failed to load at all.
  const masked = await mount(new Map(), { data: { providers: [providers[0],
    { id: 'deepseek', label: 'DeepSeek', ok: false, error: 'no API key', kind: 'balance', unit: 'USD', value: null }] } })
  assert.match(headline(masked.render('chip')), /Unavailable/)
  assert.ok(!headline(masked.render('chip')).includes('Unlimited'))
  masked.unmount()

  // A mixed headline names the unbounded provider instead of reading as the whole story.
  const mixed = await mount(new Map(), { data: { providers: [providers[0],
    { id: 'deepseek', label: 'DeepSeek', ok: true, kind: 'balance', unit: 'USD', value: 10 }] } })
  assert.match(headline(mixed.render('chip')), /\$10\.00 USD \+ Unlimited/)
  mixed.unmount()
})

test('an unlimited OpenRouter key never masks a depleted wallet', async () => {
  const depleted = { id: 'openrouter', label: 'OpenRouter', ok: true, kind: 'balance', unit: 'USD',
    value: 0, unlimited: true, detail: 'granted $10.00 / used $10.00' }
  const empty = await mount(new Map(), { data: { providers: [depleted] } })
  const emptyCard = empty.render('chip')
  assert.deepEqual(statuses(emptyCard), ['Balance depleted'])
  assert.ok(!text(emptyCard).includes('No limit set'))
  empty.unmount()

  const funded = await mount(new Map(), { data: { providers: [{ ...depleted, value: 2.5 }] } })
  const fundedCard = funded.render('chip')
  assert.deepEqual(statuses(fundedCard), ['No limit set'])
  assert.match(text(fundedCard), /\$2\.50 USD/)
  funded.unmount()

  const overdrawn = await mount(new Map(), { data: { providers: [{ ...depleted, value: -0.17 }] } })
  assert.match(text(overdrawn.render('chip')), /-\$0\.17 USD/)
  overdrawn.unmount()
})

test('only a valueless unlimited provider adds the headline suffix', async () => {
  const providers = [
    { id: 'openrouter', label: 'OpenRouter', ok: true, kind: 'balance', unit: 'USD', value: -0.17,
      unlimited: true, detail: 'granted $10.00 / used $10.17' },
    { id: 'deepseek', label: 'DeepSeek', ok: true, kind: 'balance', unit: 'USD', value: null,
      unlimited: true, detail: 'Funded (PAYG) - balance not exposed by API' },
  ]
  const app = await mount(new Map(), { data: { providers } })
  const card = app.render('chip')
  assert.match(headline(card), /-\$0\.17 USD \+ Unlimited/)
  assert.equal((headline(card).match(/Unlimited/g) || []).length, 1)
  app.unmount()
})

test('does not repeat a detail line already used as the provider figure', async () => {
  const detail = 'Funded (PAYG) - balance not exposed by API'
  const app = await mount(new Map(), { data: { providers: [
    { id: 'zai', label: 'Z.ai / GLM', ok: true, kind: 'balance', unit: 'USD', value: null, detail },
  ] } })
  assert.equal(text(app.render('chip')).split(detail).length - 1, 1)
  app.unmount()
})

test('provider failures say why they failed', async () => {
  const cases = [
    ['provider request failed (HTTP 403)', /refused this request \(403\)/],
    ['provider request failed (HTTP 401)', /Session expired/],
    ['provider request failed (HTTP 429)', /rate limiting/],
    ['provider request failed (HTTP 500)', /server error/],
    ['provider request timed out', /timed out/],
    ['provider unreachable', /Could not reach/],
    ['token expired — run `claude` once to refresh', /Session expired/],
    ['no OAuth token', /No credentials found/],
    ['no ~/.codex/auth.json', /No credentials found/],
    ['something unexpected', /Could not load this provider/],
  ]
  for (const [error, expected] of cases) {
    const providers = [{ id: 'claude', label: 'Claude', ok: false, error, kind: 'usage', unit: '%', value: null }]
    const app = await mount(new Map(), { data: { providers } })
    const card = app.render('chip')
    assert.match(text(card), expected, `error=${error}`)
    // The raw transport string itself stays out of the visible copy.
    assert.ok(!text(card).includes(error.replace(/[.*+?^${}()|[\]\\]/g, '')), `leaked raw: ${error}`)
    app.unmount()
  }
})

test('a balance provider whose only window is monthly still gets the usage tier', async () => {
  // Deliberate rule: the highest published window colours the dot for balance-kind
  // rows too (primary/weekly already did before the monthly window existed), and the
  // funded balance stays visible beside it.
  const providers = [
    { id: 'nous', label: 'Nous Portal', ok: true, kind: 'balance', unit: 'USD', value: 12.34,
      plan: 'Hermes', limit_reached: false,
      monthly_usage_percent: 95, monthly_reset_at: '2026-10-14T01:56:53Z' },
  ]
  const app = await mount(new Map(), { data: { providers } })
  const card = app.render('chip')
  assert.deepEqual(statuses(card), ['High usage'])
  assert.deepEqual(progressbars(card), ['Nous Portal monthly usage'])
  assert.match(text(card), /12\.34 USD/)
  app.unmount()
})

test('an unmounted plugin backend names the fix, and only then', async () => {
  // The dashboard imports a plugin's Python once, at server start, and only when the
  // plugin is in that profile's plugins.enabled allow-list. An unmounted route 404s
  // with "No such API endpoint" — the card must say so rather than re-advise a retry.
  const unmounted = {
    isError: true,
    error: new Error('404: {"detail":"No such API endpoint: /api/plugins/provider-balance/summary"}'),
  }
  const app = await mount(new Map(), unmounted)
  assert.match(text(app.render('pane')), /hermes plugins enable provider-balance/)
  assert.match(text(app.render('chip')), /hermes plugins enable provider-balance/)
  app.unmount()

  // An ordinary transport failure keeps the plain copy and gets no config advice.
  const plain = await mount(new Map(), { isError: true, error: new Error('Hermes desktop bridge unavailable') })
  const copy = text(plain.render('pane'))
  assert.match(copy, /Could not load provider data/)
  assert.ok(!copy.includes('plugins enable'), `unexpected hint: ${copy}`)
  plain.unmount()
})

test('restart backend is rendered, calls its scoped route, and disables in flight', async () => {
  const calls = []
  const app = await mount(new Map(), { data: { providers } }, {
    load: (...args) => { calls.push(args); return { ok: true } },
    mutationStates: [{}, { isPending: true }],
  })
  const button = nodes(app.render('chip')).find(node => node.type === 'button' && node.props.children === 'Restarting…')
  assert.ok(button)
  assert.equal(button.props.disabled, true)
  assert.equal(button.props['aria-label'], "Restart this plugin's backend (reloads plugin_api.py without restarting the app)")
  app.unmount()

  const clickable = await mount(new Map(), { data: { providers } }, {
    load: (...args) => { calls.push(args); return { ok: true } },
  })
  const restart = nodes(clickable.render('chip')).find(node => node.type === 'button' && node.props.children === 'Restart backend')
  restart.props.onClick()
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1))), ['/restart', { method: 'POST' }])
  clickable.unmount()
})

test('restart backend reports failed bodies and invalidates after success', async () => {
  const failedNotifications = []
  const failed = await mount(new Map(), { data: { providers } }, {
    load: () => ({ ok: false, error: 'source did not compile' }),
    notifications: failedNotifications,
  })
  nodes(failed.render('chip')).find(node => node.type === 'button' && node.props.children === 'Restart backend').props.onClick()
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(JSON.parse(JSON.stringify(failedNotifications)), [{ kind: 'error', message: 'Reload failed. source did not compile' }])
  failed.unmount()

  const invalidations = []
  const successNotifications = []
  const succeeded = await mount(new Map(), { data: { providers } }, {
    load: () => ({ ok: true }), invalidations, notifications: successNotifications,
  })
  nodes(succeeded.render('chip')).find(node => node.type === 'button' && node.props.children === 'Restart backend').props.onClick()
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(JSON.parse(JSON.stringify(invalidations)), [{ queryKey: ['provider-balance', 'summary'] }])
  assert.deepEqual(JSON.parse(JSON.stringify(successNotifications)), [{ kind: 'info', message: 'Plugin backend reloaded' }])
  succeeded.unmount()
})
