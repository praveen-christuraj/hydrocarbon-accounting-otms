// Only resolve keys from the current table. A saved view cannot introduce
// fields, labels or renderers that the report did not supply.
export function resolveView(columns, view = {}) {
  const byKey = new Map(columns.map((item) => [item.key, item]))
  const keys = new Set([...(view.order || []), ...byKey.keys()])
  const ordered = [...keys].filter((key) => byKey.has(key)).map((key) => byKey.get(key))
  const hidden = new Set(view.hidden || [])
  const known = new Set(view.order || [])
  const visible = ordered.filter((item) =>
    known.has(item.key) ? !hidden.has(item.key) : item.enabled !== false)
  // A filter can remove all saved dynamic columns. Keep the table usable.
  return { ordered, visible: visible.length ? visible : ordered.slice(0, 1) }
}

export function sortDirection(view, key) {
  if (view?.sort_by !== key) return undefined
  return view.descending ? 'descending' : 'ascending'
}

export function sortChanged(previous, saved) {
  return (previous?.sort_by || '') !== (saved.sort_by || '') ||
    Boolean(previous?.descending) !== Boolean(saved.descending)
}
