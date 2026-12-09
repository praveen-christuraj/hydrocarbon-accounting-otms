import { apiGet } from './apiClient'

const convertMaterialBalanceColumnFromApi = (row) => {
  return {
    columnKey: row.column_key || '',
    columnLabel: row.column_label || '',
    columnOrder: Number(row.column_order || 1),
    columnType: row.column_type || '',
    movementDirection: row.movement_direction || '',
    includeInMaterialBalance: row.include_in_material_balance || 'Yes',
    includeInBookClosing: row.include_in_book_closing || 'Yes',
    isInternalTransfer: row.is_internal_transfer || 'No',
  }
}

const convertMaterialBalanceRowFromApi = (row) => {
  return {
    accountingDate: row.accounting_date || '',

    locationCode: row.location_code || '',
    locationName: row.location_name || '',

    tankAssetCode: row.tank_asset_code || '',
    tankAssetName: row.tank_asset_name || '',

    productName: row.product_name || '',

    values: row.values || {},

    rowsCount: Number(row.rows_count || 0),
    lastTicketNumber: row.last_ticket_number || '',
  }
}

const buildQueryString = (filters = {}) => {
  const params = new URLSearchParams()

  if (filters.locationCode) {
    params.append('location_code', filters.locationCode)
  }

  if (filters.tankAssetCode) {
    params.append('tank_asset_code', filters.tankAssetCode)
  }

  if (filters.dateFrom) {
    params.append('date_from', filters.dateFrom)
  }

  if (filters.dateTo) {
    params.append('date_to', filters.dateTo)
  }

  if (filters.status) {
    params.append('status', filters.status)
  }

  if (filters.unit) {
    params.append('unit', filters.unit)
  }

  // Observed drained water is shown as its own section, beside — never inside —
  // the hydrocarbon columns.
  if (filters.includeWater === false) {
    params.append('include_water', 'false')
  }

  return params.toString()
}

export const getMaterialBalanceReport = async (filters = {}) => {
  const queryString = buildQueryString(filters)

  const path = queryString
    ? `/reports/material-balance-report?${queryString}`
    : '/reports/material-balance-report'

  const data = await apiGet(path)

  return {
    template: {
      id: data?.template?.id || null,
      locationCode: data?.template?.location_code || '',
      templateName: data?.template?.template_name || '',
    },
    water: data?.water
      ? {
          measure: data.water.measure || 'WATER_OBSERVED_BBL',
          basis: data.water.basis || '',
          rows: data.water.rows || [],
          summary: data.water.summary || null,
          notes: data.water.notes || [],
        }
      : null,
    columns: (data?.columns || []).map(convertMaterialBalanceColumnFromApi),
    rows: (data?.rows || []).map(convertMaterialBalanceRowFromApi),
    coverage: data?.coverage
      ? {
          unmappedOperations: (data.coverage.unmapped_operations || []).map((operation) => ({
            operationCode: operation.operation_code || '',
            operationLabel: operation.operation_label || '',
            operationCategory: operation.operation_category || '',
            operationSign: operation.operation_sign || '',
          })),
          unmappedLedgerRowsCount: Number(data.coverage.unmapped_ledger_rows_count || 0),
        }
      : null,
  }
}
