import { apiGet, apiPost, apiPut, apiDelete } from './apiClient'

/**
 * Production / Dispatch / Stock reconciliation API.
 *
 * Request bodies use the backend snake_case contract (pydantic `extra=forbid`).
 * Response objects are converted to camelCase for policies/runs/lines; nested
 * preview structures (evidence, coverage matrix, water rows) keep their backend
 * keys and are rendered directly by the reconciliation pages.
 */

const toPolicyFromApi = (item) => ({
  id: item.id,
  locationCode: item.location_code || '',
  policyName: item.policy_name || '',
  effectiveFrom: item.effective_from || '',
  effectiveTo: item.effective_to || '',
  signOffTimelineDays: item.sign_off_timeline_days ?? 60,
  stockAllowNonClosingFallback: item.stock_allow_non_closing_fallback || 'Yes',
  stockAllowCarryForward: item.stock_allow_carry_forward || 'Yes',
  stockAllowFirstDayOpeningOverride: item.stock_allow_first_day_opening_override || 'Yes',
  waterIncludeInBookClosing: item.water_include_in_book_closing || 'No',
  waterDensityKgM3: item.water_density_kg_m3 ?? 1000,
  mappingMode: item.mapping_mode || 'AUTO_CATEGORY',
  enforceMakerChecker: item.enforce_maker_checker || 'Yes',
  allowDailyUnderAggregate: item.allow_daily_under_aggregate || 'No',
  accountingModeEnabled: item.accounting_mode_enabled || 'No',
  version: item.version ?? 1,
  status: item.status || 'Active',
  remarks: item.remarks || '',
  createdBy: item.created_by || '',
  updatedBy: item.updated_by || '',
  createdAt: item.created_at,
  updatedAt: item.updated_at,
  mappings: (item.mappings || []).map(toMappingFromApi),
})

const toMappingFromApi = (item) => ({
  id: item.id,
  stage: item.stage || 'PRODUCTION',
  sourceFamily: item.source_family || 'TANK_LEDGER',
  entryLayoutType: item.entry_layout_type || '',
  operationTypeCode: item.operation_type_code || '',
  tankOperationCode: item.tank_operation_code || '',
  assetCode: item.asset_code || '',
  assetTypeCode: item.asset_type_code || '',
  streamName: item.stream_name || '',
  productName: item.product_name || '',
  accountingRole: item.accounting_role || 'PRODUCTION',
  measureCode: item.measure_code || 'NSV_BBL',
  measurementGroup: item.measurement_group || '',
  authority: item.authority || 'AUTHORITATIVE',
  effectiveFrom: item.effective_from || '',
  effectiveTo: item.effective_to || '',
  status: item.status || 'Active',
  remarks: item.remarks || '',
})

export const toMappingToApi = (mapping) => ({
  stage: String(mapping.stage || 'PRODUCTION').toUpperCase(),
  source_family: String(mapping.sourceFamily || '').toUpperCase(),
  entry_layout_type: mapping.entryLayoutType ? String(mapping.entryLayoutType).trim() : null,
  operation_type_code: mapping.operationTypeCode ? String(mapping.operationTypeCode).trim() : null,
  tank_operation_code: mapping.tankOperationCode ? String(mapping.tankOperationCode).trim() : null,
  asset_code: mapping.assetCode ? String(mapping.assetCode).trim() : null,
  asset_type_code: mapping.assetTypeCode ? String(mapping.assetTypeCode).trim() : null,
  stream_name: mapping.streamName ? String(mapping.streamName).trim() : null,
  product_name: mapping.productName ? String(mapping.productName).trim() : null,
  accounting_role: String(mapping.accountingRole || '').toUpperCase(),
  measure_code: String(mapping.measureCode || 'NSV_BBL').toUpperCase(),
  measurement_group: mapping.measurementGroup ? String(mapping.measurementGroup).trim() : null,
  authority: String(mapping.authority || 'AUTHORITATIVE').toUpperCase(),
  effective_from: mapping.effectiveFrom || null,
  effective_to: mapping.effectiveTo || null,
  status: mapping.status || 'Active',
  remarks: mapping.remarks ? String(mapping.remarks).trim() : null,
})

const toPolicyToApi = (policy) => ({
  location_code: String(policy.locationCode || '').trim(),
  policy_name: String(policy.policyName || 'Default Policy').trim(),
  effective_from: policy.effectiveFrom,
  effective_to: policy.effectiveTo || null,
  sign_off_timeline_days: Number(policy.signOffTimelineDays ?? 60),
  stock_allow_non_closing_fallback: policy.stockAllowNonClosingFallback || 'Yes',
  stock_allow_carry_forward: policy.stockAllowCarryForward || 'Yes',
  stock_allow_first_day_opening_override: policy.stockAllowFirstDayOpeningOverride || 'Yes',
  water_include_in_book_closing: policy.waterIncludeInBookClosing || 'No',
  water_density_kg_m3: Number(policy.waterDensityKgM3 ?? 1000),
  mapping_mode: policy.mappingMode || 'AUTO_CATEGORY',
  enforce_maker_checker: policy.enforceMakerChecker || 'Yes',
  allow_daily_under_aggregate: policy.allowDailyUnderAggregate || 'No',
  accounting_mode_enabled: policy.accountingModeEnabled || 'No',
  status: policy.status || 'Active',
  remarks: policy.remarks || null,
})

const toRunFromApi = (item) => ({
  id: item.id,
  runNumber: item.run_number || '',
  locationCode: item.location_code || '',
  stage: item.stage || '',
  periodType: item.period_type || '',
  periodStart: item.period_start,
  periodEndExclusive: item.period_end_exclusive,
  periodEnd: item.period_end_inclusive,
  periodLabel: item.period_label || '',
  policyId: item.policy_id,
  policyVersion: item.policy_version,
  status: item.status,
  revision: item.revision,
  coverageStatus: item.coverage_status,
  isStale: item.is_stale,
  staleReason: item.stale_reason,
  dueDate: item.due_date,
  overdue: item.overdue,
  createdBy: item.created_by,
  createdAt: item.created_at,
  submittedByDisplay: item.submitted_by_display,
  submittedAt: item.submitted_at,
  signedOffByDisplay: item.signed_off_by_display,
  signedOffAt: item.signed_off_at,
  rejectedByDisplay: item.rejected_by_display,
  rejectedAt: item.rejected_at,
  withdrawnByDisplay: item.withdrawn_by_display,
  withdrawnAt: item.withdrawn_at,
  replacesRunId: item.replaces_run_id,
  supersededByRunId: item.superseded_by_run_id,
  comments: item.comments || '',
  measures: item.measures || [],
  assetCode: item.asset_code || '',
  productName: item.product_name || '',
  scopeSnapshot: item.scope_snapshot,
  policySnapshot: item.policy_snapshot,
  lines: (item.lines || []).map(toLineFromApi),
  evidence: item.evidence || [],
  history: item.history || [],
})

const toLineFromApi = (line) => ({
  id: line.id,
  runId: line.run_id,
  accountingLeaf: line.accounting_leaf,
  productName: line.product_name || '',
  metric: line.metric,
  measureCode: line.measure_code,
  assetCode: line.asset_code || '',
  boundaryDate: line.boundary_date,
  capturedQuantity: line.captured_quantity,
  capturedAvailable: line.captured_available,
  decision: line.decision,
  enteredQuantity: line.entered_quantity,
  finalQuantity: line.final_quantity,
  varianceQuantity: line.variance_quantity,
  coverageStatus: line.coverage_status,
  isProvisional: line.is_provisional,
  reason: line.reason || '',
  sourceSummary: line.source_summary || {},
})

// ---------------------------------------------------------------------------
// Reference data and policies
// ---------------------------------------------------------------------------

export const getReconciliationReferenceData = async (locationCode) => {
  const query = locationCode ? `?location_code=${encodeURIComponent(locationCode)}` : ''
  const data = await apiGet(`/reconciliations/reference-data${query}`)
  return {
    ...data,
    policies: (data.policies || []).map(toPolicyFromApi),
  }
}

export const getReconciliationPolicies = async (locationCode) => {
  const query = locationCode ? `?location_code=${encodeURIComponent(locationCode)}` : ''
  const data = await apiGet(`/reconciliations/policies${query}`)
  return (data || []).map(toPolicyFromApi)
}

export const createReconciliationPolicy = async (policy) => {
  const data = await apiPost('/reconciliations/policies', {
    ...toPolicyToApi(policy),
    mappings: (policy.mappings || []).map(toMappingToApi),
  })
  return toPolicyFromApi(data)
}

export const updateReconciliationPolicy = async (policyId, policy) => {
  const payload = { ...toPolicyToApi(policy) }
  // The update contract intentionally does not accept a location change.
  delete payload.location_code
  if (policy.mappings) payload.mappings = policy.mappings.map(toMappingToApi)
  payload.increment_version = policy.incrementVersion !== false
  const data = await apiPut(`/reconciliations/policies/${policyId}`, payload)
  return toPolicyFromApi(data)
}

export const deleteReconciliationPolicy = (policyId) =>
  apiDelete(`/reconciliations/policies/${policyId}`)

// ---------------------------------------------------------------------------
// Preview / coverage / water / accounting values
// ---------------------------------------------------------------------------

export const previewReconciliation = (request) =>
  apiPost('/reconciliations/preview', request)

export const getReconciliationCoverage = (params) => {
  const search = new URLSearchParams()
  Object.entries(params || {}).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') search.append(key, value)
  })
  return apiGet(`/reconciliations/coverage?${search.toString()}`)
}

export const getWaterDrains = (params) => {
  const search = new URLSearchParams()
  Object.entries(params || {}).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') search.append(key, value)
  })
  return apiGet(`/reconciliations/water-drains?${search.toString()}`)
}

export const getAccountingValues = (params) => {
  const search = new URLSearchParams()
  Object.entries(params || {}).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') search.append(key, value)
  })
  return apiGet(`/reconciliations/accounting-values?${search.toString()}`)
}

export const getEffectiveCoverage = (params = {}) => {
  const search = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') search.append(key, value)
  })
  const query = search.toString()
  return apiGet(query ? `/reconciliations/effective-coverage?${query}` : '/reconciliations/effective-coverage')
}

// ---------------------------------------------------------------------------
// Runs
// ---------------------------------------------------------------------------

export const createReconciliationRun = async (request) => {
  const data = await apiPost('/reconciliations/runs', request)
  return toRunFromApi(data)
}

export const getReconciliationRuns = async (params = {}) => {
  const search = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') search.append(key, value)
  })
  const query = search.toString()
  const data = await apiGet(query ? `/reconciliations/runs?${query}` : '/reconciliations/runs')
  return {
    items: (data.items || []).map(toRunFromApi),
    total: data.total || 0,
  }
}

export const getReconciliationRun = async (runId) => {
  const data = await apiGet(`/reconciliations/runs/${runId}`)
  return toRunFromApi(data)
}

export const updateReconciliationLines = async (runId, lines) => {
  const data = await apiPut(`/reconciliations/runs/${runId}/lines`, {
    lines: lines.map((line) => ({
      line_id: line.lineId,
      decision: line.decision,
      entered_quantity:
        line.enteredQuantity === '' || line.enteredQuantity === undefined || line.enteredQuantity === null
          ? null
          : Number(line.enteredQuantity),
      reason: line.reason || null,
    })),
  })
  return toRunFromApi(data)
}

const runAction = async (runId, action, body = {}) => {
  const data = await apiPost(`/reconciliations/runs/${runId}/${action}`, body)
  return toRunFromApi(data)
}

export const submitReconciliationRun = (runId, body = {}) => runAction(runId, 'submit', body)
export const signOffReconciliationRun = (runId, body) => runAction(runId, 'sign-off', body)
export const rejectReconciliationRun = (runId, body) => runAction(runId, 'reject', body)
export const withdrawReconciliationRun = (runId, body) => runAction(runId, 'withdraw', body)
export const supersedeReconciliationRun = (runId, body) => runAction(runId, 'supersede', body)
