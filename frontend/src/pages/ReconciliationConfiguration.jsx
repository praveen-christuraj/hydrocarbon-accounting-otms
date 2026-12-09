import { useCallback, useEffect, useMemo, useState } from 'react'
import PageHeader from '../components/common/PageHeader'
import AlertMessage from '../components/common/AlertMessage'
import FormDialog from '../components/common/FormDialog'
import Icon from '../components/common/Icon'
import PaginationControls, { paginateRows, usePageSize } from '../components/common/PaginationControls'
import ProductSelect from '../components/common/ProductSelect'
import { useConfirm } from '../components/common/ConfirmProvider'
import { usePermissions } from '../hooks/usePermissions'
import useActionFeedback from '../hooks/useActionFeedback'
import { logUiAction } from '../utils/actionLogger'
import {
  createReconciliationPolicy,
  deleteReconciliationPolicy,
  getReconciliationReferenceData,
  updateReconciliationPolicy,
} from '../api/reconciliationApi'

const MODULE = 'Reconciliation Configuration'
const TIMELINE_PRESETS = [30, 45, 60, 90, 120, 180]

const emptyPolicy = {
  locationCode: '',
  policyName: 'Default Policy',
  effectiveFrom: '',
  effectiveTo: '',
  signOffTimelineDays: 60,
  stockAllowNonClosingFallback: 'Yes',
  stockAllowCarryForward: 'Yes',
  stockAllowFirstDayOpeningOverride: 'Yes',
  waterIncludeInBookClosing: 'No',
  waterDensityKgM3: 1000,
  mappingMode: 'AUTO_CATEGORY',
  enforceMakerChecker: 'Yes',
  allowDailyUnderAggregate: 'No',
  accountingModeEnabled: 'No',
  status: 'Active',
  remarks: '',
}

const emptyMapping = {
  stage: 'PRODUCTION',
  sourceFamily: 'TANK_LEDGER',
  entryLayoutType: '',
  operationTypeCode: '',
  tankOperationCode: '',
  assetCode: '',
  assetTypeCode: '',
  streamName: '',
  productName: '',
  accountingRole: 'PRODUCTION',
  measureCode: 'NSV_BBL',
  measurementGroup: '',
  authority: 'AUTHORITATIVE',
  effectiveFrom: '',
  effectiveTo: '',
  status: 'Active',
  remarks: '',
}

const STAGE_LABELS = { PRODUCTION: 'Production', DISPATCH: 'Dispatch', STOCK: 'Stock' }
const ROLE_LABELS = {
  PRODUCTION: 'Production',
  OTHER_RECEIPT: 'Other Receipt',
  DISPATCH: 'Dispatch',
  INTERNAL_TRANSFER: 'Internal Transfer',
  DRAIN_WATER: 'Drain Water (observed)',
  STOCK_SNAPSHOT: 'Stock Snapshot',
  EXCLUDED: 'Excluded',
}
const MEASURE_LABELS = {
  NSV_BBL: 'NSV (BBL)',
  GSV_BBL: 'GSV (BBL)',
  LT: 'Long Tons (LT)',
  MT: 'Metric Tons (MT)',
  WATER_OBSERVED_BBL: 'Observed Water (BBL)',
}

const yesNo = ['Yes', 'No']

function ReconciliationConfiguration({ locations = [], loggedInUser }) {
  const confirm = useConfirm()
  const { hasPermission } = usePermissions(loggedInUser)
  const canView = hasPermission('View Reconciliation Policy')
  const canCreate = hasPermission('Create Reconciliation Policy')
  const canEdit = hasPermission('Edit Reconciliation Policy')
  const canDelete = hasPermission('Delete Reconciliation Policy')

  const feedback = useActionFeedback()
  const { notifySuccess, notifyError, clearSuccess, clearError } = feedback

  const activeLocations = useMemo(
    () => (locations || []).filter((location) => String(location.status) === 'Active'),
    [locations]
  )
  const [locationCode, setLocationCode] = useState('')
  const [reference, setReference] = useState(null)
  const [policies, setPolicies] = useState([])
  const [selectedPolicyId, setSelectedPolicyId] = useState(null)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [page, setPage] = useState(1)
  const pageSize = usePageSize()

  const [policyOpen, setPolicyOpen] = useState(false)
  const [editingPolicyId, setEditingPolicyId] = useState(null)
  const [policyForm, setPolicyForm] = useState(emptyPolicy)
  const [policyError, setPolicyError] = useState('')

  const [mappingOpen, setMappingOpen] = useState(false)
  const [mappingIndex, setMappingIndex] = useState(-1)
  const [mappingForm, setMappingForm] = useState(emptyMapping)
  const [mappingError, setMappingError] = useState('')

  // Defaults to the first active location without writing state from an effect.
  const effectiveLocation = locationCode || activeLocations[0]?.locationCode || ''

  const load = useCallback(async () => {
    if (!effectiveLocation || !canView) return
    setLoading(true)
    clearError()
    try {
      const data = await getReconciliationReferenceData(effectiveLocation)
      setReference(data)
      setPolicies(data.policies || [])
      setSelectedPolicyId((current) => {
        if (current && (data.policies || []).some((policy) => policy.id === current)) return current
        return (data.policies || [])[0]?.id ?? null
      })
    } catch (error) {
      notifyError(error.message || 'Unable to load reconciliation configuration')
      setPolicies([])
    } finally {
      setLoading(false)
    }
  }, [effectiveLocation, canView, notifyError, clearError])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load()
  }, [load])

  const selectedPolicy = policies.find((policy) => policy.id === selectedPolicyId) || null
  const visiblePolicies = paginateRows(policies, page, pageSize)

  const openCreate = () => {
    clearSuccess()
    clearError()
    setEditingPolicyId(null)
    setPolicyForm({
      ...emptyPolicy,
      locationCode: effectiveLocation,
      effectiveFrom: new Date().toISOString().slice(0, 10),
    })
    setPolicyError('')
    setPolicyOpen(true)
    logUiAction(MODULE, 'Open Create Policy Dialog', { locationCode })
  }

  const openEdit = (policy) => {
    clearSuccess()
    clearError()
    setEditingPolicyId(policy.id)
    setPolicyForm({
      ...policy,
      effectiveTo: policy.effectiveTo || '',
      remarks: policy.remarks || '',
    })
    setPolicyError('')
    setPolicyOpen(true)
    logUiAction(MODULE, 'Open Edit Policy Dialog', { policyId: policy.id })
  }

  const submitPolicy = async (event) => {
    event.preventDefault()
    // Water density is fixed at 1000 kg/m³ (owner decision).
    const payload = { ...policyForm, waterDensityKgM3: 1000 }
    if (!(editingPolicyId ? canEdit : canCreate)) {
      setPolicyError('You do not have permission to save reconciliation policies.')
      return
    }
    if (!payload.effectiveFrom) {
      setPolicyError('An effective-from date is required.')
      return
    }
    if (Number(payload.signOffTimelineDays) < 0) {
      setPolicyError('The sign-off timeline must be zero or more days.')
      return
    }
    setSaving(true)
    setPolicyError('')
    try {
      if (editingPolicyId) {
        const updated = await updateReconciliationPolicy(editingPolicyId, payload)
        notifySuccess(`Policy "${updated.policyName}" updated (version ${updated.version}).`)
        logUiAction(MODULE, 'Update Policy', { policyId: editingPolicyId })
      } else {
        const created = await createReconciliationPolicy({
          ...payload,
          locationCode: effectiveLocation,
          mappings: [],
        })
        notifySuccess(`Policy "${created.policyName}" created. Add source mappings next.`)
        setSelectedPolicyId(created.id)
        logUiAction(MODULE, 'Create Policy', { policyId: created.id })
      }
      setPolicyOpen(false)
      await load()
    } catch (error) {
      setPolicyError(error.message || 'Unable to save the policy.')
    } finally {
      setSaving(false)
    }
  }

  const removePolicy = async (policy) => {
    if (!canDelete) return
    const confirmed = await confirm({
      title: 'Delete Reconciliation Policy',
      message: `Delete policy "${policy.policyName}"? A policy with reconciliation runs cannot be deleted — set it to Inactive instead.`,
      confirmLabel: 'Delete',
      tone: 'danger',
      module: MODULE,
    })
    if (!confirmed) return
    try {
      await deleteReconciliationPolicy(policy.id)
      notifySuccess(`Policy "${policy.policyName}" deleted.`)
      logUiAction(MODULE, 'Delete Policy', { policyId: policy.id })
      await load()
    } catch (error) {
      notifyError(error.message || 'Unable to delete the policy.')
    }
  }

  const openMapping = (index = -1) => {
    clearSuccess()
    clearError()
    setMappingIndex(index)
    setMappingForm(index >= 0 ? { ...selectedPolicy.mappings[index] } : { ...emptyMapping, stage: 'PRODUCTION' })
    setMappingError('')
    setMappingOpen(true)
    logUiAction(MODULE, index >= 0 ? 'Open Edit Mapping Dialog' : 'Open Add Mapping Dialog')
  }

  const saveMappings = async (nextMappings, message) => {
    if (!selectedPolicy) return
    setSaving(true)
    try {
      await updateReconciliationPolicy(selectedPolicy.id, { ...selectedPolicy, mappings: nextMappings })
      notifySuccess(message)
      setMappingOpen(false)
      await load()
    } catch (error) {
      setMappingError(error.message || 'Unable to save the source mappings.')
      notifyError(error.message || 'Unable to save the source mappings.')
    } finally {
      setSaving(false)
    }
  }

  const submitMapping = async (event) => {
    event.preventDefault()
    if (!canEdit) {
      setMappingError('You do not have permission to edit source mappings.')
      return
    }
    if (!mappingForm.sourceFamily || !mappingForm.accountingRole) {
      setMappingError('Source family and accounting role are required.')
      return
    }
    const next = [...(selectedPolicy?.mappings || [])]
    if (mappingIndex >= 0) next[mappingIndex] = mappingForm
    else next.push(mappingForm)
    await saveMappings(next, mappingIndex >= 0 ? 'Source mapping updated.' : 'Source mapping added.')
    logUiAction(MODULE, mappingIndex >= 0 ? 'Update Mapping' : 'Create Mapping', {
      policyId: selectedPolicy?.id,
    })
  }

  const removeMapping = async (index) => {
    const confirmed = await confirm({
      title: 'Remove Source Mapping',
      message: 'Remove this source mapping? Signed-off runs keep their frozen policy snapshot; new previews and sign-offs use the remaining mappings.',
      confirmLabel: 'Remove',
      tone: 'danger',
      module: MODULE,
    })
    if (!confirmed) return
    const next = (selectedPolicy?.mappings || []).filter((_item, itemIndex) => itemIndex !== index)
    await saveMappings(next, 'Source mapping removed.')
  }

  const stageOptions = reference?.stages || ['PRODUCTION', 'DISPATCH', 'STOCK']
  const roleOptions = reference?.accounting_roles || Object.keys(ROLE_LABELS)
  const measureOptions = reference?.measures || Object.keys(MEASURE_LABELS)
  const familyOptions = reference?.source_families || []
  const compatibleMeasures = (() => {
    const role = String(mappingForm.accountingRole || '').toUpperCase()
    const all = measureOptions
    if (role === 'DRAIN_WATER') return all.filter((code) => code === 'WATER_OBSERVED_BBL')
    if (role === 'STOCK_SNAPSHOT') return all
    return all.filter((code) => code !== 'WATER_OBSERVED_BBL')
  })()

  if (!canView) {
    return (
      <div className="page">
        <AlertMessage tone="error" message="You do not have permission to view reconciliation configuration." />
      </div>
    )
  }

  return (
    <div className="page">
      <PageHeader
        title="Reconciliation Configuration"
        description="Location-specific production / dispatch / stock classification, stock boundary rules, water basis, maker-checker and the sign-off rule and timeline used by reconciliation."
        count={`${policies.length} Policies`}
        actions={
          canCreate && effectiveLocation ? (
            <button type="button" className="btn-primary" onClick={openCreate}>
              <Icon name="plus" size={16} /> New Policy
            </button>
          ) : null
        }
      />

      <AlertMessage tone="success" message={feedback.successMsg} onDismiss={clearSuccess} />
      <AlertMessage tone="error" message={feedback.errorMsg} onDismiss={clearError} />

      <div className="filter-panel">
        <div>
          <label htmlFor="recon-config-location">Location</label>
          <select
            id="recon-config-location"
            value={effectiveLocation}
            onChange={(event) => {
              setLocationCode(event.target.value)
              setPage(1)
              setSelectedPolicyId(null)
              logUiAction(MODULE, 'Change Location Filter', { locationCode: event.target.value })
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
      </div>

      {!locationCode && <AlertMessage tone="info" message="Select a location to configure its reconciliation policy." />}

      {locationCode && (
        <>
          <h3 className="section-title">Policies</h3>
          <div className="table-wrapper">
            <table>
              <thead>
                <tr>
                  <th>Policy</th>
                  <th>Effective From</th>
                  <th>Effective To</th>
                  <th>Sign-off Timeline</th>
                  <th>Mode</th>
                  <th>Version</th>
                  <th>Status</th>
                  <th>Mappings</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {visiblePolicies.map((policy) => (
                  <tr key={policy.id} className={policy.id === selectedPolicyId ? 'selected-row' : ''}>
                    <td>
                      <button type="button" className="btn-link" onClick={() => setSelectedPolicyId(policy.id)}>
                        {policy.policyName}
                      </button>
                    </td>
                    <td>{policy.effectiveFrom}</td>
                    <td>{policy.effectiveTo || 'Open'}</td>
                    <td>{policy.signOffTimelineDays} days from latest ticket saved</td>
                    <td>{policy.mappingMode === 'EXPLICIT' ? 'Explicit mappings' : 'Auto by category'}</td>
                    <td>{policy.version}</td>
                    <td>
                      <span className={`status-badge ${String(policy.status).toLowerCase()}`}>{policy.status}</span>
                    </td>
                    <td>{policy.mappings?.length || 0}</td>
                    <td>
                      <div className="table-actions">
                        <button type="button" className="btn-link" onClick={() => setSelectedPolicyId(policy.id)}>
                          View
                        </button>
                        {canEdit && (
                          <button type="button" className="btn-link" onClick={() => openEdit(policy)}>
                            Edit
                          </button>
                        )}
                        {canDelete && (
                          <button type="button" className="btn-link danger" onClick={() => removePolicy(policy)}>
                            Delete
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
                {!loading && visiblePolicies.length === 0 && (
                  <tr>
                    <td colSpan={9} className="empty-table">
                      No reconciliation policy exists for this location yet. Create one to define production,
                      dispatch and stock behaviour.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
          <PaginationControls currentPage={page} totalRows={policies.length} onPageChange={setPage} />

          {selectedPolicy && (
            <>
              <h3 className="section-title">Policy Behaviour — {selectedPolicy.policyName}</h3>
              <div className="info-grid">
                <div><span>Sign-off timeline</span><strong>{selectedPolicy.signOffTimelineDays} days after the latest eligible ticket was saved</strong></div>
                <div><span>Stock closing selection</span><strong>{selectedPolicy.stockAllowNonClosingFallback === 'Yes' ? 'Closing category first, latest non-closing gauging as a marked fallback' : 'Closing category only'}</strong></div>
                <div><span>Stock carry-forward</span><strong>{selectedPolicy.stockAllowCarryForward === 'Yes' ? 'Allowed and visibly marked' : 'Not allowed'}</strong></div>
                <div><span>First-day explicit opening</span><strong>{selectedPolicy.stockAllowFirstDayOpeningOverride === 'Yes' ? 'May replace prior closing (flagged with variance)' : 'Does not replace prior closing'}</strong></div>
                <div><span>Water basis</span><strong>Density {selectedPolicy.waterDensityKgM3} kg/m³; GOV = GSV = NSV; {selectedPolicy.waterIncludeInBookClosing === 'Yes' ? 'included in book closing' : 'informational, excluded from hydrocarbon book closing'}</strong></div>
                <div><span>Maker / checker</span><strong>{selectedPolicy.enforceMakerChecker === 'Yes' ? 'Sign-off by a different user is enforced' : 'Not enforced (admin control)'}</strong></div>
                <div><span>Daily inside a wider total</span><strong>Daily values are provisional and unallocatable inside an effective weekly/monthly sign-off</strong></div>
              </div>

              <div className="section-header-row">
                <h3 className="section-title">Source Mappings</h3>
                {canEdit && (
                  <button type="button" className="btn-secondary" onClick={() => openMapping(-1)}>
                    <Icon name="plus" size={15} /> Add Source Mapping
                  </button>
                )}
              </div>
              <div className="table-wrapper">
                <table>
                  <thead>
                    <tr>
                      <th>Stage</th>
                      <th>Source Family</th>
                      <th>Selector</th>
                      <th>Role</th>
                      <th>Measure</th>
                      <th>Group / Authority</th>
                      <th>Effective</th>
                      <th>Status</th>
                      {canEdit && <th>Actions</th>}
                    </tr>
                  </thead>
                  <tbody>
                    {(selectedPolicy.mappings || []).map((mapping, index) => (
                      <tr key={`${mapping.sourceFamily}-${mapping.stage}-${index}`}>
                        <td>{STAGE_LABELS[mapping.stage] || mapping.stage}</td>
                        <td>{familyOptions.find((family) => family.value === mapping.sourceFamily)?.label || mapping.sourceFamily}</td>
                        <td>
                          {[
                            mapping.entryLayoutType && `Layout: ${mapping.entryLayoutType}`,
                            mapping.operationTypeCode && `Operation type: ${mapping.operationTypeCode}`,
                            mapping.tankOperationCode && `Tank op: ${mapping.tankOperationCode}`,
                            mapping.assetCode && `Asset: ${mapping.assetCode}`,
                            mapping.streamName && `Stream: ${mapping.streamName}`,
                            mapping.productName && `Product: ${mapping.productName}`,
                          ]
                            .filter(Boolean)
                            .join(' · ') || 'All sources in family'}
                        </td>
                        <td>{ROLE_LABELS[mapping.accountingRole] || mapping.accountingRole}</td>
                        <td>{MEASURE_LABELS[mapping.measureCode] || mapping.measureCode}</td>
                        <td>
                          {mapping.measurementGroup || '-'} · {mapping.authority === 'COMPARISON' ? 'Comparison' : 'Authoritative'}
                        </td>
                        <td>
                          {mapping.effectiveFrom || '—'} → {mapping.effectiveTo || 'Open'}
                        </td>
                        <td>{mapping.status}</td>
                        {canEdit && (
                          <td>
                            <div className="table-actions">
                              <button type="button" className="btn-link" onClick={() => openMapping(index)}>
                                Edit
                              </button>
                              <button type="button" className="btn-link danger" onClick={() => removeMapping(index)}>
                                Remove
                              </button>
                            </div>
                          </td>
                        )}
                      </tr>
                    ))}
                    {(selectedPolicy.mappings || []).length === 0 && (
                      <tr>
                        <td colSpan={canEdit ? 9 : 8} className="empty-table">
                          No explicit mapping. The preview classifies tank evidence from the operation category and
                          sign (receipts become “Other Receipt”); configure mappings so production, dispatch and
                          duplicate tank/meter measurements are unambiguous.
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

      <FormDialog
        open={policyOpen}
        title={editingPolicyId ? 'Edit Reconciliation Policy' : 'New Reconciliation Policy'}
        description="The policy is effective-dated and versioned. Sign-off timeline and stock rules are applied by the backend at preview and sign-off."
        submitLabel={editingPolicyId ? 'Update Policy' : 'Create Policy'}
        busy={saving}
        error={policyError}
        onDismissError={() => setPolicyError('')}
        onSubmit={submitPolicy}
        onCancel={() => setPolicyOpen(false)}
        size="lg"
      >
        <div>
          <label htmlFor="policy-name">Policy Name *</label>
          <input
            id="policy-name"
            value={policyForm.policyName}
            onChange={(event) => setPolicyForm({ ...policyForm, policyName: event.target.value })}
            maxLength={150}
          />
        </div>
        <div>
          <label htmlFor="policy-status">Status</label>
          <select
            id="policy-status"
            value={policyForm.status}
            onChange={(event) => setPolicyForm({ ...policyForm, status: event.target.value })}
          >
            <option value="Active">Active</option>
            <option value="Inactive">Inactive</option>
          </select>
        </div>
        <div>
          <label htmlFor="policy-from">Effective From *</label>
          <input
            id="policy-from"
            type="date"
            value={policyForm.effectiveFrom}
            onChange={(event) => setPolicyForm({ ...policyForm, effectiveFrom: event.target.value })}
          />
        </div>
        <div>
          <label htmlFor="policy-to">Effective To</label>
          <input
            id="policy-to"
            type="date"
            value={policyForm.effectiveTo}
            onChange={(event) => setPolicyForm({ ...policyForm, effectiveTo: event.target.value })}
          />
        </div>

        <div className="full-width-field">
          <label htmlFor="policy-timeline">Sign-off Rule &amp; Timeline (days)</label>
          <div className="inline-control-row">
            <input
              id="policy-timeline"
              type="number"
              min="0"
              max="3650"
              value={policyForm.signOffTimelineDays}
              onChange={(event) =>
                setPolicyForm({ ...policyForm, signOffTimelineDays: event.target.value })
              }
            />
            {TIMELINE_PRESETS.map((days) => (
              <button
                key={days}
                type="button"
                className={`chip ${Number(policyForm.signOffTimelineDays) === days ? 'chip-active' : ''}`}
                onClick={() => setPolicyForm({ ...policyForm, signOffTimelineDays: days })}
              >
                {days} days
              </button>
            ))}
          </div>
          <small>
            A reconciliation falls due this many calendar days after the latest eligible source ticket was
            saved. It is shown on the reconciliation page and flags overdue sign-offs; it does not block
            operations.
          </small>
        </div>

        <div>
          <label htmlFor="policy-mapping-mode">Classification Mode</label>
          <select
            id="policy-mapping-mode"
            value={policyForm.mappingMode}
            onChange={(event) => setPolicyForm({ ...policyForm, mappingMode: event.target.value })}
          >
            <option value="AUTO_CATEGORY">Auto from tank category / sign (with warnings)</option>
            <option value="EXPLICIT">Explicit source mappings only</option>
          </select>
        </div>
        <div>
          <label htmlFor="policy-maker-checker">Maker / Checker</label>
          <select
            id="policy-maker-checker"
            value={policyForm.enforceMakerChecker}
            onChange={(event) => setPolicyForm({ ...policyForm, enforceMakerChecker: event.target.value })}
          >
            {yesNo.map((value) => (
              <option key={value} value={value}>{value === 'Yes' ? 'Enforce — sign-off by another user' : 'Do not enforce'}</option>
            ))}
          </select>
        </div>

        <div>
          <label htmlFor="policy-stock-fallback">Non-closing Stock Fallback</label>
          <select
            id="policy-stock-fallback"
            value={policyForm.stockAllowNonClosingFallback}
            onChange={(event) =>
              setPolicyForm({ ...policyForm, stockAllowNonClosingFallback: event.target.value })
            }
          >
            {yesNo.map((value) => (
              <option key={value} value={value}>
                {value === 'Yes' ? 'Allow — latest non-closing gauging, visibly marked' : 'Do not allow'}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="policy-stock-carry">Stock Carry-Forward</label>
          <select
            id="policy-stock-carry"
            value={policyForm.stockAllowCarryForward}
            onChange={(event) => setPolicyForm({ ...policyForm, stockAllowCarryForward: event.target.value })}
          >
            {yesNo.map((value) => (
              <option key={value} value={value}>
                {value === 'Yes' ? 'Allow — carried value visibly marked with its date' : 'Do not allow'}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="policy-first-day">First-Day Explicit Opening</label>
          <select
            id="policy-first-day"
            value={policyForm.stockAllowFirstDayOpeningOverride}
            onChange={(event) =>
              setPolicyForm({ ...policyForm, stockAllowFirstDayOpeningOverride: event.target.value })
            }
          >
            {yesNo.map((value) => (
              <option key={value} value={value}>
                {value === 'Yes' ? 'May replace prior closing (flagged with variance)' : 'Keep prior closing'}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="policy-water">Drained Water in Book Closing</label>
          <select
            id="policy-water"
            value={policyForm.waterIncludeInBookClosing}
            onChange={(event) =>
              setPolicyForm({ ...policyForm, waterIncludeInBookClosing: event.target.value })
            }
          >
            <option value="No">Informational only (recommended)</option>
            <option value="Yes">Include observed water in book closing</option>
          </select>
        </div>
        <div>
          <label htmlFor="policy-water-density">Water Density (kg/m³)</label>
          <input id="policy-water-density" type="number" value={1000} readOnly disabled />
          <small>Fixed at 1,000 kg/m³ — GOV = GSV = NSV for water (owner decision).</small>
        </div>
        <div>
          <label htmlFor="policy-accounting-mode">Accounting Mode</label>
          <select
            id="policy-accounting-mode"
            value={policyForm.accountingModeEnabled}
            onChange={(event) =>
              setPolicyForm({ ...policyForm, accountingModeEnabled: event.target.value })
            }
          >
            <option value="No">Captured default (reconciliation sign-off only)</option>
            <option value="Yes">Signed-off values available to accounting reports</option>
          </select>
        </div>
        <div className="full-width-field">
          <label htmlFor="policy-remarks">Remarks</label>
          <textarea
            id="policy-remarks"
            rows={3}
            value={policyForm.remarks}
            onChange={(event) => setPolicyForm({ ...policyForm, remarks: event.target.value })}
          />
        </div>
      </FormDialog>

      <FormDialog
        open={mappingOpen}
        title={mappingIndex >= 0 ? 'Edit Source Mapping' : 'Add Source Mapping'}
        description="Select the operational evidence and declare what it means for accounting. Leave a selector blank to apply to every source in that family."
        submitLabel={mappingIndex >= 0 ? 'Update Mapping' : 'Add Mapping'}
        busy={saving}
        error={mappingError}
        onDismissError={() => setMappingError('')}
        onSubmit={submitMapping}
        onCancel={() => setMappingOpen(false)}
        size="lg"
      >
        <div>
          <label htmlFor="mapping-stage">Stage *</label>
          <select
            id="mapping-stage"
            value={mappingForm.stage}
            onChange={(event) => {
              const stage = event.target.value
              setMappingForm({
                ...mappingForm,
                stage,
                accountingRole: stage === 'STOCK' ? 'STOCK_SNAPSHOT' : mappingForm.accountingRole === 'STOCK_SNAPSHOT' ? 'PRODUCTION' : mappingForm.accountingRole,
                measureCode: stage === 'STOCK' ? 'NSV_BBL' : mappingForm.measureCode,
              })
            }}
          >
            {stageOptions.map((stage) => (
              <option key={stage} value={stage}>{STAGE_LABELS[stage] || stage}</option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="mapping-family">Source Family *</label>
          <select
            id="mapping-family"
            value={mappingForm.sourceFamily}
            onChange={(event) => setMappingForm({ ...mappingForm, sourceFamily: event.target.value })}
          >
            {familyOptions.map((family) => (
              <option key={family.value} value={family.value}>{family.label}</option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="mapping-layout">Entry Layout</label>
          <select
            id="mapping-layout"
            value={mappingForm.entryLayoutType}
            onChange={(event) => setMappingForm({ ...mappingForm, entryLayoutType: event.target.value })}
          >
            <option value="">Any layout</option>
            {(reference?.entry_layouts || []).map((layout) => (
              <option key={layout} value={layout}>{layout}</option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="mapping-operation-type">Operation Type</label>
          <select
            id="mapping-operation-type"
            value={mappingForm.operationTypeCode}
            onChange={(event) => setMappingForm({ ...mappingForm, operationTypeCode: event.target.value })}
          >
            <option value="">Any operation type</option>
            {(reference?.operation_types || []).map((operationType) => (
              <option key={operationType.operation_type_code} value={operationType.operation_type_code}>
                {operationType.operation_type_name} ({operationType.operation_type_code})
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="mapping-tank-op">Tank Operation Code</label>
          <select
            id="mapping-tank-op"
            value={mappingForm.tankOperationCode}
            onChange={(event) => setMappingForm({ ...mappingForm, tankOperationCode: event.target.value })}
          >
            <option value="">Any tank operation</option>
            {(reference?.tank_operations || []).map((operation) => (
              <option key={operation.operation_code} value={operation.operation_code}>
                {operation.operation_label} ({operation.operation_code})
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="mapping-asset">Asset Code</label>
          <input
            id="mapping-asset"
            value={mappingForm.assetCode}
            onChange={(event) => setMappingForm({ ...mappingForm, assetCode: event.target.value })}
            placeholder="Any asset"
          />
        </div>
        <div>
          <label htmlFor="mapping-stream">Meter Stream Name</label>
          <input
            id="mapping-stream"
            value={mappingForm.streamName}
            onChange={(event) => setMappingForm({ ...mappingForm, streamName: event.target.value })}
            placeholder="Flowmeter stream (optional)"
          />
        </div>
        <div>
          <label htmlFor="mapping-product">Product</label>
          <ProductSelect
            id="mapping-product"
            name="productName"
            value={mappingForm.productName}
            onChange={(event) => setMappingForm({ ...mappingForm, productName: event.target.value })}
            placeholder="Any product"
          />
        </div>
        <div>
          <label htmlFor="mapping-role">Accounting Role *</label>
          <select
            id="mapping-role"
            value={mappingForm.accountingRole}
            onChange={(event) => {
              const role = event.target.value
              setMappingForm({
                ...mappingForm,
                accountingRole: role,
                measureCode: role === 'DRAIN_WATER' ? 'WATER_OBSERVED_BBL' : mappingForm.measureCode,
              })
            }}
          >
            {roleOptions.map((role) => (
              <option key={role} value={role}>{ROLE_LABELS[role] || role}</option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="mapping-measure">Measure *</label>
          <select
            id="mapping-measure"
            value={mappingForm.measureCode}
            onChange={(event) => setMappingForm({ ...mappingForm, measureCode: event.target.value })}
          >
            {compatibleMeasures.map((measure) => (
              <option key={measure} value={measure}>{MEASURE_LABELS[measure] || measure}</option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="mapping-group">Measurement Group</label>
          <input
            id="mapping-group"
            value={mappingForm.measurementGroup}
            onChange={(event) => setMappingForm({ ...mappingForm, measurementGroup: event.target.value })}
            placeholder="e.g. TANK-A-TRANSFER"
          />
          <small>Sources that measure the same physical movement share a group; only one may be authoritative.</small>
        </div>
        <div>
          <label htmlFor="mapping-authority">Authority</label>
          <select
            id="mapping-authority"
            value={mappingForm.authority}
            onChange={(event) => setMappingForm({ ...mappingForm, authority: event.target.value })}
          >
            <option value="AUTHORITATIVE">Authoritative</option>
            <option value="COMPARISON">Comparison evidence only</option>
          </select>
        </div>
        <div>
          <label htmlFor="mapping-from">Effective From</label>
          <input
            id="mapping-from"
            type="date"
            value={mappingForm.effectiveFrom || ''}
            onChange={(event) => setMappingForm({ ...mappingForm, effectiveFrom: event.target.value })}
          />
        </div>
        <div>
          <label htmlFor="mapping-to">Effective To</label>
          <input
            id="mapping-to"
            type="date"
            value={mappingForm.effectiveTo || ''}
            onChange={(event) => setMappingForm({ ...mappingForm, effectiveTo: event.target.value })}
          />
        </div>
        <div>
          <label htmlFor="mapping-status">Status</label>
          <select
            id="mapping-status"
            value={mappingForm.status}
            onChange={(event) => setMappingForm({ ...mappingForm, status: event.target.value })}
          >
            <option value="Active">Active</option>
            <option value="Inactive">Inactive</option>
          </select>
        </div>
        <div className="full-width-field">
          <label htmlFor="mapping-remarks">Remarks</label>
          <textarea
            id="mapping-remarks"
            rows={2}
            value={mappingForm.remarks}
            onChange={(event) => setMappingForm({ ...mappingForm, remarks: event.target.value })}
          />
        </div>
      </FormDialog>
    </div>
  )
}

export default ReconciliationConfiguration
