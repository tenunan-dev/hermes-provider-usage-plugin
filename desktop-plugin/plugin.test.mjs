import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { createContext, SourceTextModule, SyntheticModule } from 'node:vm'

const source = await readFile(new URL('./plugin.js', import.meta.url), 'utf8')
const ids = ['nous', 'claude', 'codex', 'opencode', 'commandcode', 'openrouter', 'deepseek']
const labels = ['Nous Portal', 'Claude', 'Codex', 'OpenCode', 'CommandCode', 'OpenRouter', 'DeepSeek']
const providers = ids.map((id, index) => ({
  id, label: labels[index], ok: true,
  kind: [1, 2, 3].includes(index) ? 'usage' : 'balance',
  unit: [1, 2, 3].includes(index) ? '%' : [0, 4].includes(index) ? 'credits' : 'USD',
  value: 10, plan: 'Fixture plan', next_reset_at: '2026-09-14T00:00:00Z',
}))

// Exercise the uncompiled ESM through its public contributions with host shims.
// React's subscription hook reads snapshots; notifications are tracked separately.
async function mount(storage = new Map(), query = { data: { providers } }) {
  const context = createContext({})
  const subscriptions = new Map()
  let notifications = 0
  let renderingSurface
  const jsx = (type, props) => ({ type, props })
  const sdk = {
    cn: (...values) => values.join(' '), haptic() {}, host: { notify() {} },
    queryClient: { setQueryData() {} },
    useQuery: () => query, useQueryClient: () => ({}), useMutation: () => ({}),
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
    rest() { throw new Error('Visibility must not call the backend') },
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
  return { render, get notifications() { return notifications }, unmount() {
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
function toggle(app, index, checked) {
  checkboxes(app.render('chip'))[index].props.onChange({ target: { checked } })
}

test('all known providers default visible, with labeled native checkboxes', async () => {
  const app = await mount()
  const card = app.render('chip')
  assert.equal(checkboxes(card).length, ids.length)
  assert.ok(checkboxes(card).every(node => node.props.checked))
  assert.equal(nodes(card).filter(node => node.type === 'label').length, ids.length)
  assert.match(text(card), /Usage windows: 3 of 3 reporting/)
  assert.match(text(card), /20.00 credits \+ \$20.00 USD/)
  assert.match(text(card), /Next reset/)
  assert.match(text(card), /Fixture plan/)
  app.unmount()
})

test('hiding updates rows, usage counts, both balance headlines, and survives reload', async () => {
  const storage = new Map()
  const app = await mount(storage)
  app.render('pane')
  toggle(app, 1, false)
  toggle(app, 0, false)
  toggle(app, 5, false)
  const card = app.render('chip')
  const pane = app.render('pane')
  assert.match(text(card), /Usage windows: 2 of 2 reporting/)
  assert.match(text(card), /10.00 credits \+ \$10.00 USD/)
  assert.match(text(pane), /10.00 credits \+ \$10.00 USD/)
  for (const label of ['Nous Portal', 'Claude', 'OpenRouter']) {
    // Hidden names remain only in the configuration labels, never in data rows.
    assert.equal(text(card).split(label).length - 1, 1)
    assert.ok(!text(pane).includes(label))
  }
  assert.equal(app.notifications, 6) // Both mounted surfaces receive each change.
  app.unmount()
  const reloaded = await mount(storage)
  assert.deepEqual(checkboxes(reloaded.render('chip')).map(node => node.props.checked),
    [false, false, true, true, true, false, true])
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
    [false, false, true, false, false, false, false])
  toggle(app, 1, true)
  assert.deepEqual(storage.get('visibleProviderIds'), ['claude', 'codex'])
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
    assert.ok(checkboxes(reloaded.render('chip')).every(node => !node.props.checked))
    toggle(reloaded, 6, true)
    assert.equal(checkboxes(reloaded.render('chip'))[6].props.checked, true)
    toggle(reloaded, 6, false)
    reloaded.unmount()
  }
})
