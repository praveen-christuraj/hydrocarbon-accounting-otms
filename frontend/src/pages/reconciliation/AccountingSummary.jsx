import { useCallback, useEffect, useMemo, useState } from 'react'
import PageHeader from '../../components/common/PageHeader'
import AlertMessage from '../../components/common/AlertMessage'
import PaginationControls, { paginateRows, usePageSize } from '../../components/common/PaginationControls'
import ProductSelect from '../../components/common/ProductSelect'
import { usePermissions } from '../../hooks/usePermissions'
import useActionFeedback from '../../hooks/useActionFeedback'
import { logUiAction } from '../../utils/actionLogger'
import { exportCsv } from '../../utils/exportUtils'
import { formatNumber } from '../../utils/format'
import {
  getAccountingValues,
  getReconciliationRun,
  getReconciliationRuns,
} from '../../api/reconciliationApi'

const MODULE = 'Reconciled Accounting Summary'

const PERIOD_TYPES = [
  { value: 'DAY', label: 'Day' },
  { value: 'WEEK', label: 'Week (Mon–Sun)' },
  { value: 'MONTH', label: 'Month' },
  { value: 'QUARTER', label: 'Quarter' },
  { value: 'YEAR', label: 'Year' },
  { value: 'CUSTOM', label: 'Custom range' },
]

const STAGES = [
  { value: 'PRODUCTION', label: 'Production' },
  { value: 'DISPATCH', label: 'Dispatch' },
  { value: 'STOCK', label: 'Stock' },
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

const statusClass = (status) => String(status || '').toLowerCase().replace(/[^a-z]+/g, '-')
const todayIso = () => new Date().toISOString().slice(0, 10)

function AccountingSummary({ locations, loggedInUser }) {
  const { hasPermission } = usePermissions(loggedInUser)
  const canViewAccounting = hasPermission('View Reconciled Accounting Report')
  const canViewRuns = hasPermission('View Reconciliation')
  const { notifyError, notifySuccess, errorMsg, successMsg, clearError, clearSuccess } = useActionFeedback()

  const activeLocations = useMemo(
    () => (locations || []).filter((location) => String(location.status) === 'Active'),
    [locations]
  )

  const [locationCode, setLocationCode] = useState('')
  const [stage, setStage] = useState('PRODUCTION')
  const [periodType, setPeriodType] = useState('MONTH')
  const [periodStart, setPeriodStart] = useState(todayIso())
  const [periodEnd, setPeriodEnd] = useState(todayIso())
  const [measureCode, setMeasureCode] = useState('NSV_BBL')
  const [productName, setProductName] = useState('')
  const [view, setView] = useState('effective')

  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState('')

  const [runs, setRuns] = useState([])
  const [runsLoading, setRunsLoading] = useState(false)
  const [historyRun, setHistoryRun] = useState(null)

  const [page, setPage] = useState(1)
  const [runPage, setRunPage] = useState(1)
  const pageSize = usePageSize()

  // Defaults to the first active location without writing state from an effect.
  const effectiveLocation = locationCode || activeLocations[0]?.locationCode || ''

  const loadEffective = useCallback(async () => {
    if (!effectiveLocation) return
    setLoading(true)
    setLoadError('')
    clearError()
    try {
      const result = await getAccountingValues({
        location_code: effectiveLocation,
        stage,
        period_type: periodType,
        period_start: periodStart,
        period_end: periodType === 'CUSTOM' ? periodEnd : null,
        measures: measureCode,
        product_name: productName || null,
      })
      setData(result)
      setPage(1)
      logUiAction(MODULE, 'Load Reconciled Accounting Values', {
        locationCode: effectiveLocation,
        stage,
        periodType,
        periodStart,
        measureCode,
      })
    } catch (error) {
      setData(null)
      setLoadError(error.message || 'Unable to load the reconciled accounting values.')
      notifyError(error.message || 'Unable to load the reconciled accounting values.')
    } finally {
      setLoading(false)
    }
  }, [effectiveLocation, stage, periodType, periodStart, periodEnd, measureCode, productName, notifyError, clearError])

  const loadHistory = useCallback(async () => {
    if (!effectiveLocation || !canViewRuns) return
    setRunsLoading(true)
    clearError()
    try {
      const result = await getReconciliationRuns({
        location_code: effectiveLocation,
        stage,
        limit: 200,
      })
      const filtered = (result.items || []).filter(
        (run) => run.status === 'SIGNED_OFF' || run.status === 'SUPERSEDED'
      )
      setRuns(filtered)
      setRunPage(1)
      logUiAction(MODULE, 'Load Signed-Off Reconciliation History', { locationCode: effectiveLocation, stage })
    } catch (error) {
      notifyError(error.message || 'Unable to load the signed-off history.')
      setRuns([])
    } finally {
      setRunsLoading(false)
    }
  }, [effectiveLocation, stage, canViewRuns, notifyError, clearError])

  useEffect(() => {
    if (view === 'effective') {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      loadEffective()
    } else {
      loadHistory()
    }
  }, [view, loadEffective, loadHistory])

  const lines = data?.lines || []
  const visibleLines = paginateRows(lines, page, pageSize)
  const totalRows = Object.values(data?.totals || {})
  const coverageMatrix = data?.coverage_matrix || []
  const waterSummary = data?.water?.summary || null
  const visibleRuns = paginateRows(runs, runPage, pageSize)

  const openHistoryRun = async (run) => {
    try {
      const detail = await getReconciliationRun(run.id)
      setHistoryRun(detail)
      logUiAction(MODULE, 'Open Historical Signed-Off Run', { runNumber: detail.runNumber })
    } catch (error) {
      notifyError(error.message || 'Unable to load the historical run.')
    }
  }

  const exportEffective = () => {
    if (!lines.length) {
      notifyError('Load a period with lines before exporting.')
      return
    }
    exportCsv({
      fileName: `reconciled-accounting-${stage.toLowerCase()}-${periodStart}${
        periodType === 'CUSTOM' ? `-to-${periodEnd}` : ''
      }`,
      columns: [
        { key: 'accounting_leaf', label: 'Accounting Leaf' },
        { key: 'product_name', label: 'Product' },
        { key: 'metric', label: 'Metric', format: (value) => METRIC_LABELS[value] || value },
        { key: 'measure_code', label: 'Measure' },
        { key: 'captured_quantity', label: 'Captured Quantity' },
        { key: 'effective_quantity', label: 'Effective Quantity' },
        { key: 'signed_off_quantity', label: 'Signed Off Quantity' },
        { key: 'value_source', label: 'Value Source' },
        { key: 'coverage_status', label: 'Coverage Status' },
        { key: 'notes', label: 'Notes' },
      ],
      rows: lines,
    })
    logUiAction(MODULE, 'Export Reconciled Accounting Summary', { stage, periodStart, rowCount: lines.length })
    notifySuccess('Accounting summary exported.')
  }

  if (!canViewAccounting) {
    return (
      <div className="page">
        <AlertMessage tone="error" message="You do not have permission to view the reconciled accounting summary." />
      </div>
    )
  }

  return (
    <div className="page recon-page">
      <PageHeader
        title="Reconciled Accounting Summary"
        description="Signed-off (effective) accounting values for a location, with captured operational values shown alongside. Signed-off aggregates are never split into daily values — days beneath them are provisional or unallocatable, and the historical signed-off position stays visible."
        actions={
          <button type="button" className="btn-secondary" onClick={exportEffective} disabled={!lines.length}>
            Export CSV
          </button>
        }
      />

      <AlertMessage tone="success" message={successMsg} onDismiss={clearSuccess} />
      <AlertMessage tone="error" message={errorMsg} onDismiss={clearError} />
      <AlertMessage tone="error" message={loadError} onDismiss={() => setLoadError('')} />

      <div className="filter-panel">
        <div>
          <label htmlFor="acc-location">Location</label>
          <select id="acc-location" value={effectiveLocation} onChange={(event) => setLocationCode(event.target.value)}>
            <option value="">Select location</option>
            {activeLocations.map((location) => (
              <option key={location.locationCode} value={location.locationCode}>
                {location.locationName} ({location.locationCode})
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="acc-stage">Stage</label>
          <select id="acc-stage" value={stage} onChange={(event) => setStage(event.target.value)}>
            {STAGES.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="acc-period">Period</label>
          <select id="acc-period" value={periodType} onChange={(event) => setPeriodType(event.target.value)}>
            {PERIOD_TYPES.map((period) => (
              <option key={period.value} value={period.value}>
                {period.label}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="acc-start">Accounting date{periodType === 'CUSTOM' ? ' (from)' : ''}</label>
          <input id="acc-start" type="date" value={periodStart} onChange={(event) => setPeriodStart(event.target.value)} />
        </div>
        {periodType === 'CUSTOM' && (
          <div>
            <label htmlFor="acc-end">Accounting date (to)</label>
            <input id="acc-end" type="date" value={periodEnd} onChange={(event) => setPeriodEnd(event.target.value)} />
          </div>
        )}
        <div>
          <label htmlFor="acc-measure">Measure</label>
          <select id="acc-measure" value={measureCode} onChange={(event) => setMeasureCode(event.target.value)}>
            {MEASURES.map((measure) => (
              <option key={measure.value} value={measure.value}>
                {measure.label}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="acc-product">Product</label>
          <ProductSelect
            id="acc-product"
            name="productName"
            value={productName}
            onChange={(event) => setProductName(event.target.value)}
            allowAll
          />
        </div>
      </div>

      <div className="recon-tabs" role="tablist">
        <button
          type="button"
          role="tab"
          aria-selected={view === 'effective'}
          className={`recon-tab ${view === 'effective' ? 'recon-tab-active' : ''}`}
          onClick={() => setView('effective')}
        >
          Today&apos;s effective view
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={view === 'history'}
          className={`recon-tab ${view === 'history' ? 'recon-tab-active' : ''}`}
          onClick={() => setView('history')}
          disabled={!canViewRuns}
          title={canViewRuns ? undefined : 'Requires the View Reconciliation permission'}
        >
          History — as signed off at the time
        </button>
      </div>

      {view === 'effective' && (
        <>
          {loading && <AlertMessage tone="info" message="Loading reconciled accounting values…" />}
          {!effectiveLocation && <AlertMessage tone="info" message="Select a location to view reconciled accounting." />}

          {data && (
            <>
              <div className="kpi-grid">
                {totalRows.map((total) => (
                  <div className="kpi-card" key={`${total.metric}-${total.measure_code}`}>
                    <div className="kpi-label">
                      {METRIC_LABELS[total.metric] || total.metric} · {total.measure_code}
                    </div>
                    <div className="kpi-value">
                      {total.effective_quantity === null ? 'Unallocatable' : formatNumber(total.effective_quantity, 3)}
                    </div>
                    <div className="kpi-footnote">
                      Captured {formatNumber(total.captured_quantity, 3)} ·{' '}
                      {total.complete ? 'fully signed off' : (total.value_sources || []).join(' / ')}
                    </div>
                  </div>
                ))}
                {waterSummary && (
                  <div className="kpi-card">
                    <div className="kpi-label">Water drained (observed)</div>
                    <div className="kpi-value">
                      {formatNumber(waterSummary.total_water_drained_bbl, 3)}
                      <span className="kpi-unit"> BBL</span>
                    </div>
                    <div className="kpi-footnote">
                      {formatNumber(waterSummary.total_water_drained_mt, 3)} MT ·{' '}
                      {waterSummary.included_in_hydrocarbon_book_closing
                        ? 'in book closing'
                        : 'excluded from hydrocarbon book closing'}
                    </div>
                  </div>
                )}
              </div>

              {(data.warnings || []).length > 0 && (
                <div className="recon-warnings">
                  <strong>Coverage warnings</strong>
                  <ul>
                    {data.warnings.map((warning, index) => (
                      <li key={index}>{warning}</li>
                    ))}
                  </ul>
                </div>
              )}

              <div className="table-wrapper">
                <table>
                  <thead>
                    <tr>
                      <th>Leaf</th>
                      <th>Product</th>
                      <th>Metric</th>
                      <th>Measure</th>
                      <th>Captured</th>
                      <th>Effective</th>
                      <th>Signed Off</th>
                      <th>Source</th>
                      <th>Coverage</th>
                      <th>Notes</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleLines.map((line, index) => (
                      <tr key={`${line.accounting_leaf}-${line.metric}-${line.measure_code}-${index}`}>
                        <td>{line.accounting_leaf}</td>
                        <td>{line.product_name || '-'}</td>
                        <td>{METRIC_LABELS[line.metric] || line.metric}</td>
                        <td>{line.measure_code}</td>
                        <td>{line.captured_quantity === null ? 'Unavailable' : formatNumber(line.captured_quantity, 3)}</td>
                        <td>
                          {line.effective_quantity === null ? 'Unavailable' : formatNumber(line.effective_quantity, 3)}
                        </td>
                        <td>{line.signed_off_quantity === undefined || line.signed_off_quantity === null ? '-' : formatNumber(line.signed_off_quantity, 3)}</td>
                        <td>{line.value_source}</td>
                        <td>
                          <span className={`status-badge ${statusClass(line.coverage_status)}`}>{line.coverage_status}</span>
                        </td>
                        <td>
                          {line.notes}
                          {(line.uncovered_dates || []).length > 0 && (
                            <div className="recon-source-note">
                              Uncovered: {line.uncovered_dates.join(', ')}
                            </div>
                          )}
                          {(line.covering_sign_offs || []).length > 0 && (
                            <div className="recon-source-note">
                              {line.covering_sign_offs
                                .map((row) => `${row.run_number || row.run_id} (${row.period_start || row.boundary_date})`)
                                .join(' · ')}
                            </div>
                          )}
                        </td>
                      </tr>
                    ))}
                    {visibleLines.length === 0 && (
                      <tr>
                        <td colSpan={10} className="empty-table">
                          No captured or signed-off value exists for this period and filter.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
              <PaginationControls currentPage={page} totalRows={lines.length} onPageChange={setPage} />

              {coverageMatrix.length > 0 && (
                <>
                  <h3 className="section-title">Day-by-day coverage</h3>
                  <div className="recon-matrix">
                    {coverageMatrix.map((day) => (
                      <div
                        key={day.accounting_date}
                        className={`recon-day recon-day-${statusClass(day.status)}`}
                        title={`${day.accounting_date} · ${day.status}`}
                      >
                        <span>{String(day.accounting_date).slice(8, 10)}</span>
                        <small>{day.status}</small>
                      </div>
                    ))}
                  </div>
                  <p className="recon-hint">
                    FINAL means the accounting date is covered by a signed-off day. UNALLOCATABLE means the day sits inside
                    a signed-off weekly/monthly aggregate — its daily value cannot be final. PROVISIONAL means no effective
                    sign-off covers the day yet.
                  </p>
                </>
              )}

              {data.water?.rows?.length > 0 && (
                <>
                  <h3 className="section-title">Observed free water</h3>
                  <div className="table-wrapper">
                    <table>
                      <thead>
                        <tr>
                          <th>Accounting Date</th>
                          <th>Tank</th>
                          <th>Before (BBL)</th>
                          <th>After (BBL)</th>
                          <th>Drained (BBL)</th>
                          <th>Drained (MT)</th>
                          <th>Status</th>
                        </tr>
                      </thead>
                      <tbody>
                        {data.water.rows.map((row) => (
                          <tr key={row.source_key}>
                            <td>{row.accounting_date}</td>
                            <td>{row.asset_code || '-'}</td>
                            <td>{row.water_before_bbl ?? '-'}</td>
                            <td>{row.water_after_bbl ?? '-'}</td>
                            <td>{row.water_drained_bbl ?? 'Unavailable'}</td>
                            <td>{row.water_drained_mt ?? '-'}</td>
                            <td>{row.reason || row.status}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </>
          )}
        </>
      )}

      {view === 'history' && (
        <>
          <AlertMessage
            tone="info"
            message="Every signed-off position stays visible, including runs later superseded by a replacement. Values here are frozen at sign-off time; use today's effective view for the current accounting position."
          />
          {runsLoading && <AlertMessage tone="info" message="Loading signed-off history…" />}
          <div className="table-wrapper">
            <table>
              <thead>
                <tr>
                  <th>Run</th>
                  <th>Period</th>
                  <th>Status</th>
                  <th>Coverage</th>
                  <th>Signed Off By</th>
                  <th>Replaces</th>
                  <th>Superseded By</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {visibleRuns.map((run) => (
                  <tr key={run.id} className={historyRun?.id === run.id ? 'selected-row' : ''}>
                    <td>{run.runNumber}</td>
                    <td>
                      {run.periodStart} → {run.periodEnd}
                    </td>
                    <td>
                      <span className={`status-badge ${statusClass(run.status)}`}>{run.status}</span>
                    </td>
                    <td>{run.coverageStatus}</td>
                    <td>
                      {run.signedOffByDisplay || '-'}
                      {run.signedOffAt ? <div className="recon-source-note">{run.signedOffAt}</div> : null}
                    </td>
                    <td>{run.replacesRunId || '-'}</td>
                    <td>{run.supersededByRunId || '-'}</td>
                    <td>
                      <button type="button" className="btn-link" onClick={() => openHistoryRun(run)}>
                        View frozen lines
                      </button>
                    </td>
                  </tr>
                ))}
                {!runsLoading && visibleRuns.length === 0 && (
                  <tr>
                    <td colSpan={8} className="empty-table">
                      No signed-off reconciliation exists for this location and stage yet.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
          <PaginationControls currentPage={runPage} totalRows={runs.length} onPageChange={setRunPage} />

          {historyRun && (
            <>
              <h3 className="section-title">
                {historyRun.runNumber} · frozen at sign-off ({historyRun.signedOffAt || historyRun.periodLabel})
              </h3>
              <div className="table-wrapper">
                <table>
                  <thead>
                    <tr>
                      <th>Leaf</th>
                      <th>Product</th>
                      <th>Metric</th>
                      <th>Measure</th>
                      <th>Captured at Sign-off</th>
                      <th>Final (Signed)</th>
                      <th>Variance</th>
                      <th>Decision</th>
                      <th>Reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {historyRun.lines.map((line) => (
                      <tr key={line.id}>
                        <td>{line.accountingLeaf}</td>
                        <td>{line.productName || '-'}</td>
                        <td>{METRIC_LABELS[line.metric] || line.metric}</td>
                        <td>{line.measureCode}</td>
                        <td>{formatNumber(line.capturedQuantity, 3)}</td>
                        <td>{formatNumber(line.finalQuantity, 3)}</td>
                        <td>{formatNumber(line.varianceQuantity, 3)}</td>
                        <td>{line.decision}</td>
                        <td>{line.reason || '-'}</td>
                      </tr>
                    ))}
                    {historyRun.lines.length === 0 && (
                      <tr>
                        <td colSpan={9} className="empty-table">
                          This run has no frozen lines.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
              <h3 className="section-title">Workflow history</h3>
              <div className="table-wrapper">
                <table>
                  <thead>
                    <tr>
                      <th>When</th>
                      <th>Action</th>
                      <th>Actor</th>
                      <th>Status</th>
                      <th>Reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(historyRun.history || []).map((entry) => (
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
                    {(historyRun.history || []).length === 0 && (
                      <tr>
                        <td colSpan={5} className="empty-table">
                          No workflow history was recorded for this run.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </>
      )}
    </div>
  )
}

export default AccountingSummary
