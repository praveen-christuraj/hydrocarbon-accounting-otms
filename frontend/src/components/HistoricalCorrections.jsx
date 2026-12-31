import { getHistoricalRevision, decideHistoricalRevision } from '../api/operationEntryApi'
import useActionFeedback from '../hooks/useActionFeedback'
import AlertMessage from './common/AlertMessage'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { decideHistoricalCorrection, getHistoricalReviewQueue } from '../api/operationTransactionApi'
import useLatestRead from '../hooks/useLatestRead'
import { logUiAction } from '../utils/actionLogger'
import Modal from './common/Modal'

export function HistoricalReviewQueue() {
  const [page, setPage] = useState(0)
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')
  const { beginRead, cancelRead } = useLatestRead()

  const load = async (next) => {
    logUiAction('Operation Transaction Register', 'View historical reviews', { page: next })
    const signal = beginRead()
    setPage(next)
    setResult(null)
    setError('')
    try {
      const data = await getHistoricalReviewQueue(next, signal)
      if (!signal.aborted) setResult(data)
    } catch (err) {
      if (!signal.aborted) setError(err.message)
    }
  }

  return (
    <>
      <button type="button" onClick={() => load(1)}>Historical reviews</button>
      <Modal
        open={page > 0}
        onClose={() => { cancelRead(); setPage(0) }}
        title="Pending historical corrections"
        description="Open a ticket to review its details and the proposed correction. Your own requests are excluded."
        size="xl"
      >
        {error ? <p role="alert">{error}</p> : !result ? <p>Loading requests…</p> : (
          <>
            {result.rows.length === 0 ? <p>No requests awaiting your review.</p> : (
              <div className="table-wrapper">
                <table>
                  <thead><tr><th>Ticket</th><th>Origin</th><th>Correction</th><th>Requested by</th><th>Status</th></tr></thead>
                  <tbody>
                    {result.rows.map((row) => (
                      <tr key={row.request_number}>
                        <td>
                          <Link to={`/operation-transactions/${row.transaction_id}`}
                            onClick={() => logUiAction('Historical corrections', 'Open ticket', { id: row.transaction_id })}>
                            {row.ticket_number || row.request_number}
                          </Link>
                        </td>
                        <td>{row.location_code}</td>
                        <td>{row.request_type}</td>
                        <td>{row.requested_by_display}</td><td>{row.status}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <div className="form-actions">
              <button type="button" disabled={page <= 1} onClick={() => load(page - 1)}>Previous</button>
              <span>Page {page}</span>
              <button type="button" disabled={!result.has_more} onClick={() => load(page + 1)}>Next</button>
            </div>
          </>
        )}
      </Modal>
    </>
  )
}

export function HistoricalReview({ request, onReviewed }) {
  const [remarks, setRemarks] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const decide = async (approve) => {
    if (busy || !remarks.trim()) return
    setBusy(true)
    setError('')
    try {
      const result = await decideHistoricalCorrection(
        request.transaction_id, request.id, approve, remarks.trim(),
      )
      onReviewed(result)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="info-box no-print">
      <h3>Review historical correction</h3>
      <p>{request.requested_by_display} requested {request.request_type} · {request.suggested_action}</p>
      <p><strong>Reason</strong> {request.reason}</p>
      <p>Approval lets the requester prepare a revision for independent review. The ticket remains locked and balances stay unchanged.</p>
      <label htmlFor="historical-remarks">Review remarks (required)</label>
      <textarea id="historical-remarks" rows={3} value={remarks} disabled={busy}
        onChange={(event) => setRemarks(event.target.value)} />
      {error && <p role="alert">{error}</p>}
      <div className="form-actions">
        <button type="button" disabled={busy || !remarks.trim()} onClick={() => decide(true)}>Approve for accounting checks</button>
        <button type="button" disabled={busy || !remarks.trim()} onClick={() => decide(false)}>Reject request</button>
      </div>
    </section>
  )
}

function differences(changes, prefix = '') {
  return Object.entries(changes).flatMap(([key, [before, after]]) => {
    const name = prefix + key
    if (before === after) return []
    if (before && after && typeof before === 'object' && typeof after === 'object') {
      const keys = new Set([...Object.keys(before), ...Object.keys(after)])
      return differences(Object.fromEntries([...keys].map((k) => [k, [before[k], after[k]]])), name + '.')
    }
    return [[name, before, after]]
  })
}

function ImpactTable({ changes }) {
  return (
    <div className="table-wrapper">
      <table>
        <thead><tr><th>Field</th><th>Approved</th><th>Proposed</th></tr></thead>
        <tbody>
          {differences(changes).map(([name, before, after]) => (
            <tr key={name}>
              <td style={{ overflowWrap: 'anywhere' }}>{name.replaceAll('_', ' ')}</td>
              {[before, after].map((v, index) => <td key={index} style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
                {typeof v === 'string' ? v : JSON.stringify(v) ?? '—'}
              </td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function RevisionPanel({ request, owner, canEdit, canApprove, onDecision }) {
  const { id, transaction_id: ticket, status } = request
  const [remarks, setRemarks] = useState('')
  const [busy, setBusy] = useState(false)
  const [impact, setImpact] = useState(null)
  const { notifyError, errorMsg, clearError } = useActionFeedback()
  const submitted = status === 'Historical Submitted'

  const act = async (approve) => {
    setBusy(true)
    clearError()
    try {
      logUiAction('Historical corrections', approve === undefined ? 'Preview impact' :
        approve ? 'Approve revision' : 'Reject revision', { ticket, id })
      if (approve === undefined) {
        const data = await getHistoricalRevision(ticket, id)
        if (data.status !== status) throw new Error('Request changed. Refresh the ticket.')
        setImpact(data.impact)
      } else {
        const result = await decideHistoricalRevision(ticket, id, approve, remarks.trim())
        onDecision({ ...request, status: result.status })
      }
    } catch (error) {
      notifyError(error.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="info-box no-print">
      <h3>{request.request_number} · {submitted ? 'Review accounting impact' : 'Authorized correction'}</h3>
      <p>{request.reason}</p>
      {owner && !submitted && (canEdit ? (
        <Link to={`/operation-entry?ticket=${ticket}&historicalRequest=${id}`}
          onClick={() => logUiAction('Historical corrections', 'Prepare revision', { ticket, id })}>
          Edit historical ticket
        </Link>
      ) : <p>Operation Entry access, edit, review and submission permissions are required.</p>)}
      {submitted && !impact && <button type="button" disabled={busy} onClick={() => act()}>Preview accounting impact</button>}
      {impact && <>
        <ImpactTable changes={impact.changes} />
        <p>{impact.stock_rows_checked} stock rows checked · {impact.balances.length} changed</p>
        {impact.balances.map((row) => <div key={row.ticket}>
          <h4>{row.ticket}</h4>
          <ImpactTable changes={row.changes} />
        </div>)}
        {impact.draft_runs.length > 0 && <p>Draft reconciliations requiring refresh after approval — {impact.draft_runs.join(', ')}</p>}
      </>}
      {!owner && <>
        <label htmlFor="revision-remarks">Review remarks (required)</label>
        <textarea id="revision-remarks" rows={3} value={remarks} disabled={busy} onChange={(e) => setRemarks(e.target.value)} />
        <div className="form-actions">
          {submitted && canApprove && <button type="button" disabled={busy || !impact || !remarks.trim()} onClick={() => act(true)}>
            Approve and apply changes
          </button>}
          <button type="button" disabled={busy || !remarks.trim()} onClick={() => act(false)}>
            {submitted ? 'Reject changes' : 'Withdraw authorization'}
          </button>
        </div>
      </>}
      <AlertMessage tone="error" message={errorMsg} onDismiss={clearError} />
    </section>
  )
}
