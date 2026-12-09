import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import PageHeader from '../../components/common/PageHeader'
import AlertMessage from '../../components/common/AlertMessage'
import FormDialog from '../../components/common/FormDialog'
import Icon from '../../components/common/Icon'
import PaginationControls, { paginateRows, usePageSize } from '../../components/common/PaginationControls'
import ProductSelect from '../../components/common/ProductSelect'
import { usePermissions } from '../../hooks/usePermissions'
import useActionFeedback from '../../hooks/useActionFeedback'
import { logUiAction } from '../../utils/actionLogger'
import { formatNumber } from '../../utils/format'
import {
  createReconciliationRun,
  getReconciliationReferenceData,
  getReconciliationRun,
  getReconciliationRuns,
  previewReconciliation,
  rejectReconciliationRun,
  signOffReconciliationRun,
  submitReconciliationRun,
  updateReconciliationLines,
  withdrawReconciliationRun,
} from '../../api/reconciliationApi'

const MODULE = 'Reconciliation'

const PERIOD_TYPES = [
  { value: 'DAY', label: 'Day' },
  { value: 'WEEK', label: 'Week (Mon–Sun)' },
  { value: 'MONTH', label: 'Month' },
  { value: 'QUARTER', label: 'Quarter' },
  { value: 'YEAR', label: 'Year' },
  { value: 'CUSTOM', label: 'Custom range' },
]

const MEASURES = [
  { value: 'NSV_BBL', label: 'NSV (BBL)' },
  { value: 'GSV_BBL', label: 'GSV (BBL)' },
  { value: 'LT', label: 'Long Tons (LT)' },
  { value: 'MT', label: 'Metric Tons (MT)' },
]

const METRIC_LABELS = {
  PRODUCTION: 'Production',
  OTHER_RECEIPT: 'Other Receipt',
  DISPATCH: 'Dispatch',
  INTERNAL_TRANSFER: 'Internal Transfer',
  WATER_DRAINED: 'Water Drained (observed)',
  STOCK_OPENING: 'Opening Stock',
  STOCK_CLOSING: 'Closing Stock',
}

const COVERAGE_LABELS = {
  COMPLETE: 'Complete',
  PARTIAL: 'Partial',
  UNAVAILABLE: 'Unavailable',
  CARRIED: 'Carried forward',
  FALLBACK: 'Non-closing fallback',
  FIRST_DAY_OVERRIDE: 'First-day opening override',
  MIXED: 'Mixed (partly signed off)',
  UNALLOCATABLE: 'Unallocatable',
  FINAL: 'Final',
  PROVISIONAL: 'Provisional',
  STALE: 'Stale — review',
}

const statusClass = (status) => String(status || '').toLowerCase().replace(/[^a-z]+/g, '-')

const todayIso = () => new Date().toISOString().slice(0, 10)

const emptyEdit = { decision: 'ACCEPT_CAPTURED', enteredQuantity: '', reason: '' }

function ReconciliationWorkbench({ stage, title, description, locations = [], loggedInUser }) {
  const { hasPermission } = usePermissions(loggedInUser)
  const canView = hasPermission('View Reconciliation')
  const canCreate = hasPermission('Create Reconciliation')
  const canEdit = hasPermission('Edit Reconciliation')
  const canSubmit = hasPermission('Submit Reconciliation')
  const canSignOff = hasPermission('Sign Off Reconciliation')
  const canReject = hasPermission('Reject Reconciliation')
  const canWithdraw = hasPermission('Withdraw Reconciliation')
  const canReplace = hasPermission('Replace Reconciliation')

  const feedback = useActionFeedback()
  const { notifySuccess, notifyError, clearSuccess, clearError } = feedback

  const activeLocations = useMemo(
    () => (locations || []).filter((location) => String(location.status) === 'Active'),
    [locations]
  )
  const [locationCode, setLocationCode] = useState('')
  const [policyId, setPolicyId] = useState('')
  const [periodType, setPeriodType] = useState('DAY')
  const [periodStart, setPeriodStart] = useState(todayIso())
  const [periodEnd, setPeriodEnd] = useState(todayIso())
  const [measureCode, setMeasureCode] = useState('NSV_BBL')
  const [productName, setProductName] = useState('')
  const [assetCode, setAssetCode] = useState('')

  const [reference, setReference] = useState(null)
  const [preview, setPreview] = useState(null)
  const [previewing, setPreviewing] = useState(false)
  const [previewError, setPreviewError] = useState('')

  const [runs, setRuns] = useState([])
  const [runLoading, setRunLoading] = useState(false)
  const [selectedRun, setSelectedRun] = useState(null)
  const [activeTab, setActiveTab] = useState('lines')

  const [edits, setEdits] = useState({})
  const [savingLines, setSavingLines] = useState(false)
  const [actionBusy, setActionBusy] = useState(false)
  const [actionDialog, setActionDialog] = useState(null)
  const [actionForm, setActionForm] = useState({ reason: '', supersede: false, confirmIncomplete: false })
  const [actionError, setActionError] = useState('')

  const [page, setPage] = useState(1)
  const [evidencePage, setEvidencePage] = useState(1)
  const [runPage, setRunPage] = useState(1)
  const pageSize = usePageSize()

  // Defaults to the first active location without writing state from an effect.
  const effectiveLocation = locationCode || activeLocations[0]?.locationCode || ''

  const loadReference = useCallback(async () => {
    if (!effectiveLocation) return
    try {
      const data = await getReconciliationReferenceData(effectiveLocation)
      setReference(data)
      const active = (data.policies || []).filter((policy) => policy.status === 'Active')
      setPolicyId((current) => {
        if (current && active.some((policy) => String(policy.id) === String(current))) return current
        return active[0] ? String(active[0].id) : ''
      })
    } catch (error) {
      setReference(null)
      notifyError(error.message || 'Unable to load reconciliation reference data')
    }
  }, [effectiveLocation, notifyError])

  const loadRuns = useCallback(async () => {
    if (!effectiveLocation) return
    setRunLoading(true)
    try {
      const data = await getReconciliationRuns({
        location_code: effectiveLocation,
        stage,
        limit: 200,
      })
      setRuns(data.items || [])
    } catch (error) {
      notifyError(error.message || 'Unable to load reconciliation runs')
      setRuns([])
    } finally {
      setRunLoading(false)
    }
  }, [effectiveLocation, stage, notifyError])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    loadReference()
  }, [loadReference])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    loadRuns()
    setPreview(null)
    setSelectedRun(null)
    setEdits({})
    setPage(1)
    setEvidencePage(1)
    setRunPage(1)
  }, [loadRuns])

  const requestBody = useMemo(
    () => ({
      location_code: effectiveLocation,
      stage,
      period_type: periodType,
      period_start: periodStart,
      period_end: periodType === 'CUSTOM' ? periodEnd : null,
      policy_id: policyId ? Number(policyId) : null,
      measures: [measureCode],
      product_name: productName || null,
      asset_code: assetCode || null,
    }),
    [effectiveLocation, stage, periodType, periodStart, periodEnd, policyId, measureCode, productName, assetCode]
  )

  const runPreview = async () => {
    if (!effectiveLocation) {
      setPreviewError('Select a location first.')
      return
    }
    if (!periodStart) {
      setPreviewError('Select the accounting period start date.')
      return
    }
    setPreviewing(true)
    setPreviewError('')
    clearError()
    try {
      const data = await previewReconciliation(requestBody)
      setPreview(data)
      const initial = {}
      ;(data.lines || []).forEach((line) => {
        initial[line.line_key] = { ...emptyEdit }
      })
      setEdits(initial)
      setActiveTab('lines')
      setPage(1)
      logUiAction(MODULE, `Preview ${stage} Reconciliation`, requestBody)
      if ((data.overlaps || []).length) {
        notifySuccess('Preview loaded. Existing signed-off intervals overlap this period — sign-off needs replacement.', {
          title: 'Overlap detected',
        })
      }
    } catch (error) {
      setPreviewError(error.message || 'Unable to build the reconciliation preview.')
      notifyError(error.message || 'Unable to build the reconciliation preview.')
    } finally {
      setPreviewing(false)
    }
  }

  const loadRunDetail = async (runId) => {
    try {
      const run = await getReconciliationRun(runId)
      setSelectedRun(run)
      const initial = {}
      ;(run.lines || []).forEach((line) => {
        initial[`line-${line.id}`] = {
          decision: line.decision || 'ACCEPT_CAPTURED',
          enteredQuantity: line.enteredQuantity ?? '',
          reason: line.reason || '',
        }
      })
      setEdits(initial)
      setActiveTab('lines')
    } catch (error) {
      notifyError(error.message || 'Unable to load the reconciliation run.')
    }
  }

  const createDraft = async () => {
    if (!preview) {
      notifyError('Load a preview before creating a reconciliation run.')
      return
    }
    if (!canCreate) {
      notifyError('You do not have permission to create a reconciliation run.')
      return
    }
    try {
      setActionBusy(true)
      const lines = (preview.lines || [])
        .filter((line) => (edits[line.line_key] || {}).decision === 'ENTER_VALUE')
        .map((line) => ({
          line_key: line.line_key,
          decision: 'ENTER_VALUE',
          entered_quantity: Number(edits[line.line_key].enteredQuantity),
          reason: edits[line.line_key].reason,
        }))
      const run = await createReconciliationRun({ ...requestBody, lines, comments: null })
      notifySuccess(`Draft ${run.runNumber} created.`)
      logUiAction(MODULE, 'Create Reconciliation Run', { runNumber: run.runNumber })
      await loadRuns()
      await loadRunDetail(run.id)
    } catch (error) {
      notifyError(error.message || 'Unable to create the reconciliation run.')
    } finally {
      setActionBusy(false)
    }
  }

  const saveRunLines = async () => {
    if (!selectedRun || !canEdit) return
    setSavingLines(true)
    clearError()
    try {
      const lines = (selectedRun.lines || []).map((line) => {
        const edit = edits[`line-${line.id}`] || {}
        return {
          lineId: line.id,
          decision: edit.decision || 'ACCEPT_CAPTURED',
          enteredQuantity: edit.enteredQuantity,
          reason: edit.reason,
        }
      })
      const run = await updateReconciliationLines(selectedRun.id, lines)
      setSelectedRun(run)
      notifySuccess('Reconciliation line decisions saved.')
      logUiAction(MODULE, 'Save Reconciliation Lines', { runNumber: run.runNumber })
    } catch (error) {
      notifyError(error.message || 'Unable to save the line decisions.')
    } finally {
      setSavingLines(false)
    }
  }

  const runTransition = async (action) => {
    if (!selectedRun) return
    setActionBusy(true)
    setActionError('')
    try {
      if (action === 'submit') {
        await submitReconciliationRun(selectedRun.id, {})
        notifySuccess(`Run ${selectedRun.runNumber} submitted for sign-off.`)
      } else if (action === 'sign-off' || action === 'supersede') {
        const body = {
          reason: actionForm.reason || null,
          supersede: action === 'supersede' || actionForm.supersede,
          confirm_incomplete: actionForm.confirmIncomplete,
        }
        await signOffReconciliationRun(selectedRun.id, body)
        notifySuccess(`Run ${selectedRun.runNumber} signed off.`)
      } else if (action === 'reject') {
        await rejectReconciliationRun(selectedRun.id, { reason: actionForm.reason })
        notifySuccess(`Run ${selectedRun.runNumber} rejected.`)
      } else if (action === 'withdraw') {
        await withdrawReconciliationRun(selectedRun.id, { reason: actionForm.reason || null })
        notifySuccess(`Run ${selectedRun.runNumber} withdrawn.`)
      }
      logUiAction(MODULE, `${action === 'sign-off' ? 'Sign Off' : action} Reconciliation Run`, {
        runNumber: selectedRun.runNumber,
        stage,
      })
      setActionDialog(null)
      setActionForm({ reason: '', supersede: false, confirmIncomplete: false })
      await loadRuns()
      await loadRunDetail(selectedRun.id)
    } catch (error) {
      setActionError(error.message || 'The action could not be completed.')
      notifyError(error.message || 'The action could not be completed.')
    } finally {
      setActionBusy(false)
    }
  }

  const closeSelectedRun = () => {
    setSelectedRun(null)
    setEdits({})
    setActionDialog(null)
  }

  const lineSource = selectedRun ? selectedRun.lines || [] : preview?.lines || []
  const isDraftRun = selectedRun && selectedRun.status === 'DRAFT'
  const editingEnabled = (selectedRun && isDraftRun && canEdit) || (!selectedRun && Boolean(preview) && canCreate)

  const displayLines = lineSource
  const visibleLines = paginateRows(displayLines, page, pageSize)
  const visibleRuns = paginateRows(runs, runPage, pageSize)

  const evidenceRows = selectedRun ? selectedRun.evidence || [] : preview?.evidence || []
  const visibleEvidence = paginateRows(evidenceRows, evidencePage, pageSize)

  const totals = useMemo(() => {
    const buckets = {}
    displayLines.forEach((line) => {
      const metric = line.metric
      const measure = line.measureCode || line.measure_code
      const key = `${metric}|${measure}`
      const value =
        line.finalQuantity !== undefined && line.finalQuantity !== null
          ? Number(line.finalQuantity)
          : line.capturedQuantity !== undefined
            ? line.capturedQuantity === null
              ? null
              : Number(line.capturedQuantity)
            : line.captured_quantity === null
              ? null
              : Number(line.captured_quantity)
      const bucket = buckets[key] || { metric, measure, total: 0, available: true }
      if (value === null || Number.isNaN(value)) bucket.available = false
      else bucket.total += value
      buckets[key] = bucket
    })
    return Object.values(buckets)
  }, [displayLines])

  const waterSummary = preview?.water?.summary || null
  const waterRows = preview?.water?.rows || []
  const warnings = selectedRun
    ? [selectedRun.isStale === 'Yes' ? selectedRun.staleReason : null].filter(Boolean)
    : preview?.warnings || []
  const coverageStatus = selectedRun ? selectedRun.coverageStatus : preview?.coverage_status
  const dueDate = selectedRun ? selectedRun.dueDate : preview?.due_date
  const overdue = selectedRun ? selectedRun.overdue === 'Yes' : preview?.overdue

  const updateEdit = (key, field, value) => {
    setEdits((current) => ({
      ...current,
      [key]: { ...(current[key] || emptyEdit), [field]: value },
    }))
  }

  if (!canView) {
    return (
      <div className="page">
        <AlertMessage tone="error" message="You do not have permission to view reconciliation." />
      </div>
    )
  }

  return (
    <div className="page recon-page">
      <PageHeader
        title={title}
        description={description}
        count={selectedRun ? `Run ${selectedRun.runNumber}` : `${runs.length} Runs`}
        actions={
          <>
            {selectedRun && (
              <button type="button" className="btn-secondary" onClick={closeSelectedRun}>
                Back to runs
              </button>
            )}
            <button type="button" className="btn-primary" onClick={runPreview} disabled={previewing || !effectiveLocation}>
              <Icon name="search" size={15} /> {previewing ? 'Previewing…' : 'Preview captured'}
            </button>
          </>
        }
      />

      <AlertMessage tone="success" message={feedback.successMsg} onDismiss={clearSuccess} />
      <AlertMessage tone="error" message={feedback.errorMsg} onDismiss={clearError} />
      <AlertMessage tone="error" message={previewError} onDismiss={() => setPreviewError('')} />

      <div className="filter-panel">
        <div>
          <label htmlFor="recon-location">Location</label>
          <select
            id="recon-location"
            value={effectiveLocation}
            onChange={(event) => {
              setLocationCode(event.target.value)
              logUiAction(MODULE, 'Change Reconciliation Location', { locationCode: event.target.value })
            }}
          >
            <option value="">Select location</option>
            {activeLocations.map((location) => (
              <option key={location.locationCode} value={location.locationCode}>
                {location.locationName} ({location.locationCode})
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="recon-policy">Policy</label>
          <select id="recon-policy" value={policyId} onChange={(event) => setPolicyId(event.target.value)}>
            <option value="">Auto (effective policy)</option>
            {(reference?.policies || [])
              .filter((policy) => policy.status === 'Active')
              .map((policy) => (
                <option key={policy.id} value={policy.id}>
                  {policy.policyName} · v{policy.version} · {policy.signOffTimelineDays}d
                </option>
              ))}
          </select>
        </div>
        <div>
          <label htmlFor="recon-period">Period</label>
          <select id="recon-period" value={periodType} onChange={(event) => setPeriodType(event.target.value)}>
            {PERIOD_TYPES.map((period) => (
              <option key={period.value} value={period.value}>
                {period.label}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="recon-start">{periodType === 'CUSTOM' ? 'From (accounting date)' : 'Period containing'}</label>
          <input
            id="recon-start"
            type="date"
            value={periodStart}
            onChange={(event) => setPeriodStart(event.target.value)}
          />
        </div>
        {periodType === 'CUSTOM' && (
          <div>
            <label htmlFor="recon-end">To (accounting date)</label>
            <input id="recon-end" type="date" value={periodEnd} onChange={(event) => setPeriodEnd(event.target.value)} />
          </div>
        )}
        <div>
          <label htmlFor="recon-measure">Measure</label>
          <select id="recon-measure" value={measureCode} onChange={(event) => setMeasureCode(event.target.value)}>
            {MEASURES.map((measure) => (
              <option key={measure.value} value={measure.value}>
                {measure.label}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="recon-product">Product</label>
          <ProductSelect
            id="recon-product"
            name="productName"
            value={productName}
            onChange={(event) => setProductName(event.target.value)}
            allowAll
          />
        </div>
        <div>
          <label htmlFor="recon-asset">Asset / Tank</label>
          <input
            id="recon-asset"
            value={assetCode}
            onChange={(event) => setAssetCode(event.target.value)}
            placeholder="All assets"
          />
        </div>
      </div>

      {!effectiveLocation && <AlertMessage tone="info" message="Select a location to preview reconciliation evidence." />}

      {(preview || selectedRun) && (
        <>
          <div className="kpi-grid">
            {totals
              .filter((total) => !String(total.metric).startsWith('STOCK'))
              .map((total) => (
                <div className="kpi-card" key={`${total.metric}-${total.measure}`}>
                  <div className="kpi-label">{METRIC_LABELS[total.metric] || total.metric}</div>
                  <div className="kpi-value">
                    {total.available ? formatNumber(total.total, 3) : 'Unavailable'}
                    <span className="kpi-unit"> {total.measure}</span>
                  </div>
                  <div className="kpi-footnote">
                    {total.metric === 'WATER_DRAINED'
                      ? 'Observed water — separate from NSV/GSV'
                      : total.metric === 'OTHER_RECEIPT' || total.metric === 'INTERNAL_TRANSFER'
                        ? 'Informational — not added to production'
                        : 'Captured / effective value'}
                  </div>
                </div>
              ))}
            <div className="kpi-card">
              <div className="kpi-label">Coverage</div>
              <div className="kpi-value">
                <span className={`status-badge ${statusClass(coverageStatus)}`}>
                  {COVERAGE_LABELS[coverageStatus] || coverageStatus || '—'}
                </span>
              </div>
              <div className="kpi-footnote">
                {dueDate ? `Sign-off due ${dueDate}${overdue === 'Yes' || overdue === true ? ' (overdue)' : ''}` : 'No due date yet'}
              </div>
            </div>
            {waterSummary && (
              <div className="kpi-card">
                <div className="kpi-label">Water drained (observed)</div>
                <div className="kpi-value">
                  {formatNumber(waterSummary.total_water_drained_bbl, 3)}
                  <span className="kpi-unit"> BBL</span>
                </div>
                <div className="kpi-footnote">
                  {formatNumber(waterSummary.total_water_drained_mt, 3)} MT · density 1000 kg/m³ ·{' '}
                  {waterSummary.included_in_hydrocarbon_book_closing ? 'in book closing' : 'excluded from hydrocarbon book closing'}
                </div>
              </div>
            )}
          </div>

          {overdue === 'Yes' || overdue === true ? (
            <AlertMessage
              tone="warning"
              message="This reconciliation is beyond its configured sign-off timeline. Review and sign off, or record why it remains open."
            />
          ) : null}

          {warnings.length > 0 && (
            <div className="recon-warnings">
              <strong>Coverage and classification warnings</strong>
              <ul>
                {warnings.map((warning, index) => (
                  <li key={index}>{warning}</li>
                ))}
              </ul>
            </div>
          )}

          {(preview?.duplicate_conflicts || []).length > 0 && (
            <div className="recon-warnings recon-warnings-error">
              <strong>Duplicate measurement points — sign-off blocked</strong>
              <ul>
                {preview.duplicate_conflicts.map((conflict, index) => (
                  <li key={index}>
                    {conflict.message} · Group {conflict.measurement_group || '-'} ({conflict.metric} {conflict.measure_code})
                  </li>
                ))}
              </ul>
            </div>
          )}

          {(preview?.overlaps || []).length > 0 && (
            <div className="recon-warnings">
              <strong>Existing effective sign-offs overlapping this period</strong>
              <ul>
                {preview.overlaps.map((overlap, index) => (
                  <li key={index}>
                    {overlap.run_number || `Run ${overlap.run_id}`} · {overlap.metric} {overlap.measure_code} ·{' '}
                    {overlap.period_start} → {overlap.period_end} · value {overlap.value ?? 'unavailable'}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {selectedRun && (
            <div className="recon-run-bar">
              <div>
                <strong>{selectedRun.runNumber}</strong> · {selectedRun.periodLabel} ·{' '}
                <span className={`status-badge ${statusClass(selectedRun.status)}`}>{selectedRun.status}</span>{' '}
                <span className={`status-badge ${statusClass(selectedRun.coverageStatus)}`}>
                  {COVERAGE_LABELS[selectedRun.coverageStatus] || selectedRun.coverageStatus}
                </span>
                {selectedRun.isStale === 'Yes' && <span className="status-badge rejected">STALE</span>}
              </div>
              <div className="table-actions">
                {isDraftRun && canEdit && (
                  <button type="button" className="btn-secondary" onClick={saveRunLines} disabled={savingLines}>
                    {savingLines ? 'Saving…' : 'Save decisions'}
                  </button>
                )}
                {selectedRun.status === 'DRAFT' && canSubmit && (
                  <button type="button" className="btn-secondary" onClick={() => runTransition('submit')} disabled={actionBusy}>
                    Submit
                  </button>
                )}
                {selectedRun.status === 'SUBMITTED' && canSignOff && (
                  <button
                    type="button"
                    className="btn-primary"
                    onClick={() => {
                      setActionForm({ reason: '', supersede: false, confirmIncomplete: false })
                      setActionError('')
                      setActionDialog('sign-off')
                    }}
                  >
                    Sign off
                  </button>
                )}
                {selectedRun.status === 'SUBMITTED' && canSignOff && canReplace && (preview?.overlaps || []).length > 0 && (
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => {
                      setActionForm({ reason: '', supersede: true, confirmIncomplete: false })
                      setActionError('')
                      setActionDialog('supersede')
                    }}
                  >
                    Replace overlapping
                  </button>
                )}
                {(selectedRun.status === 'DRAFT' || selectedRun.status === 'SUBMITTED') && canReject && (
                  <button
                    type="button"
                    className="btn-link danger"
                    onClick={() => {
                      setActionForm({ reason: '', supersede: false, confirmIncomplete: false })
                      setActionError('')
                      setActionDialog('reject')
                    }}
                  >
                    Reject
                  </button>
                )}
                {(selectedRun.status === 'DRAFT' || selectedRun.status === 'SUBMITTED') && canWithdraw && (
                  <button
                    type="button"
                    className="btn-link"
                    onClick={() => {
                      setActionForm({ reason: '', supersede: false, confirmIncomplete: false })
                      setActionError('')
                      setActionDialog('withdraw')
                    }}
                  >
                    Withdraw
                  </button>
                )}
              </div>
            </div>
          )}

          <div className="recon-tabs" role="tablist">
            {[
              ['lines', 'Lines'],
              ['evidence', `Evidence (${evidenceRows.length})`],
              ['water', `Water (${waterRows.length})`],
              ['history', 'History'],
            ].map(([key, label]) => (
              <button
                key={key}
                type="button"
                role="tab"
                aria-selected={activeTab === key}
                className={`recon-tab ${activeTab === key ? 'recon-tab-active' : ''}`}
                onClick={() => setActiveTab(key)}
              >
                {label}
              </button>
            ))}
          </div>

          {activeTab === 'lines' && (
            <>
              <div className="table-wrapper">
                <table>
                  <thead>
                    <tr>
                      <th>Leaf / Asset</th>
                      <th>Product</th>
                      <th>Metric</th>
                      <th>Measure</th>
                      <th>Captured</th>
                      <th>Decision</th>
                      <th>Entered</th>
                      <th>Final</th>
                      <th>Variance</th>
                      <th>Coverage</th>
                      <th>Reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleLines.map((line) => {
                      const key = selectedRun ? `line-${line.id}` : line.line_key
                      const edit = edits[key] || emptyEdit
                      const captured = selectedRun ? line.capturedQuantity : line.captured_quantity
                      const available = selectedRun ? line.capturedAvailable : line.captured_available
                      const finalValue = selectedRun ? line.finalQuantity : edit.decision === 'ENTER_VALUE' ? edit.enteredQuantity : captured
                      const variance =
                        finalValue !== '' && finalValue !== null && captured !== null && captured !== undefined
                          ? Number(finalValue) - Number(captured)
                          : null
                      const isStock = String(line.metric).startsWith('STOCK')
                      const summary = selectedRun ? line.sourceSummary : null
                      return (
                        <tr key={key}>
                          <td>
                            {line.accountingLeaf || line.accounting_leaf}
                            {isStock && (summary?.selected_source || line.selected_source) ? (
                              <div className="recon-source-note">
                                from {(summary?.selected_source || line.selected_source)?.ticket_number || 'ticket'} on{' '}
                                {(summary?.selected_source || line.selected_source)?.accounting_date}
                              </div>
                            ) : null}
                          </td>
                          <td>{line.productName ?? line.product_name ?? '-'}</td>
                          <td>{METRIC_LABELS[line.metric] || line.metric}</td>
                          <td>{line.measureCode || line.measure_code}</td>
                          <td>{available === 'Yes' || available === true ? formatNumber(captured, 3) : 'Unavailable'}</td>
                          <td>
                            {editingEnabled ? (
                              <select
                                value={edit.decision}
                                onChange={(event) => updateEdit(key, 'decision', event.target.value)}
                                aria-label={`Decision for ${line.accountingLeaf || line.accounting_leaf}`}
                              >
                                <option value="ACCEPT_CAPTURED">Accept captured</option>
                                <option value="ENTER_VALUE">Enter value</option>
                              </select>
                            ) : (
                              (line.decision || '').replace('_', ' ')
                            )}
                          </td>
                          <td>
                            {editingEnabled && edit.decision === 'ENTER_VALUE' ? (
                              <input
                                type="number"
                                step="0.000001"
                                className="table-input"
                                value={edit.enteredQuantity}
                                onChange={(event) => updateEdit(key, 'enteredQuantity', event.target.value)}
                                aria-label="Entered reconciled value"
                              />
                            ) : selectedRun ? (
                              line.enteredQuantity ?? '-'
                            ) : (
                              '-'
                            )}
                          </td>
                          <td>{finalValue === '' || finalValue === null || finalValue === undefined ? '-' : formatNumber(finalValue, 3)}</td>
                          <td>
                            {variance === null ? '-' : (
                              <span className={variance === 0 ? '' : 'kpi-negative'}>{formatNumber(variance, 3)}</span>
                            )}
                          </td>
                          <td>
                            <span className={`status-badge ${statusClass(line.coverageStatus || line.coverage_status)}`}>
                              {COVERAGE_LABELS[line.coverageStatus || line.coverage_status] ||
                                line.coverageStatus ||
                                line.coverage_status}
                            </span>
                          </td>
                          <td>
                            {editingEnabled && edit.decision === 'ENTER_VALUE' ? (
                              <input
                                type="text"
                                className="table-input"
                                value={edit.reason}
                                onChange={(event) => updateEdit(key, 'reason', event.target.value)}
                                placeholder="Required reason"
                                aria-label="Reason for entered value"
                              />
                            ) : (
                              line.reason || summary?.selected_source?.note || '-'
                            )}
                          </td>
                        </tr>
                      )
                    })}
                    {visibleLines.length === 0 && (
                      <tr>
                        <td colSpan={11} className="empty-table">
                          No reconciliation line has been captured for this period and filter.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
              <PaginationControls currentPage={page} totalRows={displayLines.length} onPageChange={setPage} />

              {!selectedRun && preview && canCreate && (
                <div className="recon-action-row">
                  <button type="button" className="btn-primary" onClick={createDraft} disabled={actionBusy}>
                    {actionBusy ? 'Creating…' : 'Create draft reconciliation'}
                  </button>
                  <span className="recon-hint">
                    Lines left as “Accept captured” are saved exactly as shown. Every entered value needs a reason.
                  </span>
                </div>
              )}
            </>
          )}

          {activeTab === 'evidence' && (
            <>
              <div className="table-wrapper">
                <table>
                  <thead>
                    <tr>
                      <th>Accounting Date</th>
                      <th>Source</th>
                      <th>Ticket</th>
                      <th>Asset / Stream</th>
                      <th>Category / Sign</th>
                      <th>Role</th>
                      <th>Measure</th>
                      <th>Inclusion</th>
                      <th>Reason / Quality</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleEvidence.map((row, index) => {
                      const details = row.details || {}
                      const quality = details.data_quality || []
                      return (
                        <tr key={`${row.source_key}-${index}`}>
                          <td>{row.accounting_date || '-'}</td>
                          <td>{row.source_family}</td>
                          <td>
                            {row.transaction_id ? (
                              <Link to={`/operation-transactions/${row.transaction_id}`}>
                                {row.ticket_number || row.transaction_id}
                              </Link>
                            ) : (
                              row.ticket_number || '-'
                            )}
                          </td>
                          <td>{row.stream_name || row.asset_code || '-'}</td>
                          <td>
                            {details.category || row.category || '-'} / {details.sign || row.sign || '-'}
                          </td>
                          <td>{row.role ? METRIC_LABELS[row.metric] || row.metric : 'Unclassified'}</td>
                          <td>{row.measure_code || '-'}</td>
                          <td>
                            <span className={`status-badge ${statusClass(row.inclusion)}`}>{row.inclusion}</span>
                          </td>
                          <td>{[row.reason, ...(quality || [])].filter(Boolean).join(' · ') || '-'}</td>
                        </tr>
                      )
                    })}
                    {visibleEvidence.length === 0 && (
                      <tr>
                        <td colSpan={9} className="empty-table">
                          No eligible source evidence was found for this period.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
              <PaginationControls currentPage={evidencePage} totalRows={evidenceRows.length} onPageChange={setEvidencePage} />
            </>
          )}

          {activeTab === 'water' && (
            <>
              {selectedRun && !preview && (
                <AlertMessage
                  tone="info"
                  message="Water detail rows are built with a preview. Use “Preview captured” for this period to see the before/after readings; the signed-off water quantities are on the Lines tab."
                />
              )}
              <AlertMessage
                tone="info"
                message="Observed free water = free water before minus after, reported as its own volume measure (BBL, m³ and MT at density 1000 kg/m³). GOV = GSV = NSV for water. It is not hydrocarbon NSV/GSV and is excluded from the hydrocarbon book closing by default."
              />
              <div className="table-wrapper">
                <table>
                  <thead>
                    <tr>
                      <th>Accounting Date</th>
                      <th>Tank / Asset</th>
                      <th>Ticket</th>
                      <th>Before (BBL)</th>
                      <th>After (BBL)</th>
                      <th>Drained (BBL)</th>
                      <th>Drained (m³)</th>
                      <th>Drained (MT)</th>
                      <th>Status / Reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {waterRows.map((row) => (
                      <tr key={row.source_key}>
                        <td>{row.accounting_date}</td>
                        <td>{row.asset_code || '-'}</td>
                        <td>
                          {row.transaction_id ? (
                            <Link to={`/operation-transactions/${row.transaction_id}`}>
                              {row.ticket_number || row.transaction_id}
                            </Link>
                          ) : (
                            row.ticket_number || '-'
                          )}
                        </td>
                        <td>{row.water_before_bbl ?? '-'}</td>
                        <td>{row.water_after_bbl ?? '-'}</td>
                        <td>{row.water_drained_bbl ?? 'Unavailable'}</td>
                        <td>{row.water_drained_m3 ?? '-'}</td>
                        <td>{row.water_drained_mt ?? '-'}</td>
                        <td>
                          <span className={`status-badge ${statusClass(row.status)}`}>{row.status}</span>
                          {row.reason ? ` · ${row.reason}` : ''}
                        </td>
                      </tr>
                    ))}
                    {waterRows.length === 0 && (
                      <tr>
                        <td colSpan={9} className="empty-table">
                          No draining operation was captured in this period. Missing evidence is shown as unavailable,
                          never as zero.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {activeTab === 'history' && (
            <div className="table-wrapper">
              <table>
                <thead>
                  <tr>
                    <th>When</th>
                    <th>Action</th>
                    <th>Actor</th>
                    <th>Status change</th>
                    <th>Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {(selectedRun?.history || []).map((entry) => (
                    <tr key={entry.id}>
                      <td>{entry.acted_at}</td>
                      <td>{entry.action}</td>
                      <td>{entry.actor_display || '-'}</td>
                      <td>
                        {entry.old_status || '-'} → {entry.new_status || '-'}
                      </td>
                      <td>{entry.reason || '-'}</td>
                    </tr>
                  ))}
                  {(!selectedRun || (selectedRun.history || []).length === 0) && (
                    <tr>
                      <td colSpan={5} className="empty-table">
                        Open a saved run to see its immutable workflow history.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      <h3 className="section-title">Reconciliation Runs</h3>
      <div className="table-wrapper">
        <table>
          <thead>
            <tr>
              <th>Run</th>
              <th>Period</th>
              <th>Status</th>
              <th>Coverage</th>
              <th>Due</th>
              <th>Created By</th>
              <th>Signed Off By</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {visibleRuns.map((run) => (
              <tr key={run.id} className={selectedRun?.id === run.id ? 'selected-row' : ''}>
                <td>{run.runNumber}</td>
                <td>
                  {run.periodStart} → {run.periodEnd}
                  <div className="recon-source-note">{run.periodType}</div>
                </td>
                <td>
                  <span className={`status-badge ${statusClass(run.status)}`}>{run.status}</span>
                  {run.isStale === 'Yes' && <span className="status-badge rejected">STALE</span>}
                </td>
                <td>{COVERAGE_LABELS[run.coverageStatus] || run.coverageStatus}</td>
                <td>{run.dueDate || '-'}</td>
                <td>{run.createdBy || '-'}</td>
                <td>
                  {run.signedOffByDisplay || '-'}
                  {run.signedOffAt ? <div className="recon-source-note">{run.signedOffAt}</div> : null}
                </td>
                <td>
                  <button type="button" className="btn-link" onClick={() => loadRunDetail(run.id)}>
                    Open
                  </button>
                </td>
              </tr>
            ))}
            {!runLoading && visibleRuns.length === 0 && (
              <tr>
                <td colSpan={8} className="empty-table">
                  No reconciliation run exists for this location and stage yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <PaginationControls currentPage={runPage} totalRows={runs.length} onPageChange={setRunPage} />

      <FormDialog
        open={Boolean(actionDialog)}
        title={
          actionDialog === 'reject'
            ? 'Reject Reconciliation'
            : actionDialog === 'withdraw'
              ? 'Withdraw Reconciliation'
              : actionDialog === 'supersede'
                ? 'Replace Overlapping Reconciliation'
                : 'Sign Off Reconciliation'
        }
        description={
          actionDialog === 'sign-off' || actionDialog === 'supersede'
            ? 'Sign-off freezes the captured and entered values for accounting. It never changes operational tickets. Replacing an effective interval supersedes the overlapping sign-off and keeps its history.'
            : 'The action is recorded in the reconciliation history and the audit log.'
        }
        submitLabel={
          actionDialog === 'reject'
            ? 'Reject'
            : actionDialog === 'withdraw'
              ? 'Withdraw'
              : actionDialog === 'supersede'
                ? 'Replace & sign off'
                : 'Sign off'
        }
        busy={actionBusy}
        error={actionError}
        onDismissError={() => setActionError('')}
        onSubmit={(event) => {
          event.preventDefault()
          runTransition(actionDialog)
        }}
        onCancel={() => setActionDialog(null)}
        columns={1}
      >
        <div>
          <label htmlFor="action-reason">
            Reason {actionDialog === 'reject' || actionDialog === 'supersede' ? '*' : ''}
          </label>
          <textarea
            id="action-reason"
            rows={3}
            value={actionForm.reason}
            onChange={(event) => setActionForm({ ...actionForm, reason: event.target.value })}
            placeholder={
              actionDialog === 'reject'
                ? 'Explain what must be corrected'
                : actionDialog === 'supersede'
                  ? 'Why the effective reconciliation is being replaced'
                  : 'Optional note for the audit trail'
            }
          />
        </div>
        {(actionDialog === 'sign-off' || actionDialog === 'supersede') && (
          <>
            <label className="recon-check">
              <input
                type="checkbox"
                checked={actionForm.supersede}
                onChange={(event) => setActionForm({ ...actionForm, supersede: event.target.checked })}
              />
              Supersede any overlapping effective sign-off for the same leaf, metric and measure
            </label>
            <label className="recon-check">
              <input
                type="checkbox"
                checked={actionForm.confirmIncomplete}
                onChange={(event) => setActionForm({ ...actionForm, confirmIncomplete: event.target.checked })}
              />
              Confirm sign-off even though some lines are unavailable (a reason is then required)
            </label>
          </>
        )}
      </FormDialog>
    </div>
  )
}

export default ReconciliationWorkbench
