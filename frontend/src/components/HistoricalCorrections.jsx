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
                  <thead><tr><th>Ticket</th><th>Origin</th><th>Correction</th><th>Requested by</th></tr></thead>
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
                        <td>{row.requested_by_display}</td>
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
      <p>Approval queues accounting checks. The ticket remains locked and balances stay unchanged.</p>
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
