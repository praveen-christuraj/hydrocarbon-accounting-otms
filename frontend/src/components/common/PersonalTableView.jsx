import { useState } from 'react'
import { apiPut } from '../../api/apiClient'
import useActionFeedback from '../../hooks/useActionFeedback'
import { logUiAction } from '../../utils/actionLogger'
import { resolveView } from '../../utils/personalTableView'
import AlertMessage from './AlertMessage'
import Modal from './Modal'
import './PersonalTableView.css'

export default function PersonalTableView({ module, columns, view = {}, disabled, onSaved }) {
  const [draft, setDraft] = useState(null)
  const [search, setSearch] = useState('')
  const [saving, setSaving] = useState(false)
  const { notifySuccess, notifyError, clearError, errorMsg } = useActionFeedback()

  const open = () => {
    const { ordered, visible } = resolveView(columns, view)
    logUiAction(module, 'Open personal view')
    clearError()
    setSearch('')
    setDraft({
      ordered,
      visible: new Set(visible.map((item) => item.key)),
      sort: visible.some((item) => item.key === view.sort_by) ? view.sort_by : '',
      descending: Boolean(view.descending),
    })
  }

  const move = (from, to) => {
    const ordered = [...draft.ordered]
    ordered.splice(to, 0, ...ordered.splice(from, 1))
    setDraft({ ...draft, ordered })
  }

  const changeVisible = (visible) => {
    setDraft({ ...draft, visible, sort: visible.has(draft.sort) ? draft.sort : '' })
  }

  const save = async (reset) => {
    if (saving || (!reset && !draft.visible.size)) return
    const order = draft.ordered.map((item) => item.key)
    // Preserve preferences for payload fields missing from this result.
    const absent = (view.order || []).filter((key) => !order.includes(key))
    const body = reset ? {} : {
      order: [...order, ...absent],
      hidden: [...order.filter((key) => !draft.visible.has(key)),
        ...absent.filter((key) => view.hidden.includes(key))],
      sort_by: draft.sort || null,
      descending: Boolean(draft.sort && draft.descending),
    }
    try {
      setSaving(true)
      logUiAction(module, reset ? 'Reset personal view' : 'Save personal view')
      const saved = await apiPut(`/me/table-views/${module}`, body)
      setDraft(null)
      notifySuccess(reset ? 'Default view restored.' : 'View saved for your account.')
      onSaved(saved)
    } catch (error) {
      notifyError(error.message || 'Unable to save view')
    } finally {
      setSaving(false)
    }
  }

  return (
    <>
      <button className="btn-secondary no-print" type="button" disabled={disabled || !columns.length} onClick={open}>
        My view
      </button>
      {draft && (
        <Modal open title="My view" size="lg" onClose={() => !saving && setDraft(null)}
          description="Choose columns and row order for your account on this page."
          footer={<>
            <button type="button" className="btn-secondary" disabled={saving} onClick={() => save(true)}>Reset to default</button>
            <button type="button" className="btn-secondary" disabled={saving} onClick={() => setDraft(null)}>Cancel</button>
            <button type="button" disabled={saving || !draft.visible.size} onClick={() => save(false)}>
              {saving ? 'Saving…' : 'Save view'}
            </button>
          </>}>
          <AlertMessage tone="error" message={errorMsg} onDismiss={clearError} />
          <fieldset disabled={saving} className="personal-view">
            <div className="personal-view-sort">
              <label>Sort rows by
                <select value={draft.sort} onChange={(event) => setDraft({ ...draft, sort: event.target.value })}>
                  <option value="">Default order</option>
                  {draft.ordered.filter((item) => draft.visible.has(item.key)).map(({ key, label }) =>
                    <option key={key} value={key}>{label}</option>)}
                </select>
              </label>
              <label>Direction
                <select disabled={!draft.sort} value={draft.descending ? 'desc' : 'asc'}
                  onChange={(event) => setDraft({ ...draft, descending: event.target.value === 'desc' })}>
                  <option value="asc">Ascending</option>
                  <option value="desc">Descending</option>
                </select>
              </label>
            </div>
            <input type="search" aria-label="Find columns" placeholder="Find columns" value={search}
              onChange={(event) => setSearch(event.target.value)} />
            <div className="personal-view-controls">
              <strong aria-live="polite">{draft.visible.size} of {draft.ordered.length} visible</strong>
              <button type="button" onClick={() => changeVisible(new Set(draft.ordered.map((item) => item.key)))}>Show all</button>
              <button type="button" onClick={() => changeVisible(new Set())}>Clear all</button>
            </div>
            {!draft.visible.size && <p role="alert">Choose at least one column.</p>}
            <div className="personal-view-list">
              {draft.ordered.map(({ key, label }, index) =>
                label.toLowerCase().includes(search.trim().toLowerCase()) && (
                  <div className="personal-view-row" key={key}>
                    <label><input type="checkbox" checked={draft.visible.has(key)} onChange={(event) => {
                      const visible = new Set(draft.visible)
                      if (event.target.checked) visible.add(key)
                      else visible.delete(key)
                      changeVisible(visible)
                    }} />{label}</label>
                    <button type="button" disabled={!index} aria-label={`Move ${label} to first`} onClick={() => move(index, 0)}>First</button>
                    <button type="button" disabled={!index} aria-label={`Move ${label} up`} onClick={() => move(index, index - 1)}>↑</button>
                    <button type="button" disabled={index === draft.ordered.length - 1} aria-label={`Move ${label} down`} onClick={() => move(index, index + 1)}>↓</button>
                  </div>
                ))}
            </div>
          </fieldset>
        </Modal>
      )}
    </>
  )
}
