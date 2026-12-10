import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  createProduct,
  deleteProduct,
  getProducts,
  invalidateProductOptions,
  setProductDefault,
  updateProduct,
} from '../api/productApi'
import PageHeader from '../components/common/PageHeader'
import AlertMessage from '../components/common/AlertMessage'
import FormDialog from '../components/common/FormDialog'
import Icon from '../components/common/Icon'
import DataTableToolbar from '../components/common/DataTableToolbar'
import PaginationControls, { paginateRows, usePageSize } from '../components/common/PaginationControls'
import { useConfirm } from '../components/common/ConfirmProvider'
import { useDataFilters } from '../hooks/useDataFilters'
import { usePermissions } from '../hooks/usePermissions'
import { logUiAction } from '../utils/actionLogger'

const MODULE = 'Product Master'
const COLUMNS = [
  { key: 'productCode', label: 'Product Code' },
  { key: 'productName', label: 'Product Name' },
  { key: 'productCategory', label: 'Category', type: 'select' },
  { key: 'baseUnit', label: 'Base Unit', type: 'select' },
  { key: 'defaultDensityKgM3', label: 'Default Density (kg/m³)', type: 'number' },
  { key: 'displayOrder', label: 'Display Order', type: 'number' },
  { key: 'status', label: 'Status', type: 'select' },
  { key: 'updatedBy', label: 'Updated By' },
]

const CATEGORIES = ['Hydrocarbon', 'Refined Product', 'Condensate', 'Water', 'Gas', 'Other']
const UNITS = ['BBL', 'M3', 'LT', 'MT', 'KG']

const emptyForm = {
  productCode: '',
  productName: '',
  productCategory: 'Hydrocarbon',
  baseUnit: 'BBL',
  defaultDensityKgM3: '',
  displayOrder: 0,
  description: '',
  status: 'Active',
}

const IMPORT_FIELDS = [
  { key: 'productCode', label: 'Product Code', required: true },
  { key: 'productName', label: 'Product Name', required: true },
  { key: 'productCategory', label: 'Category' },
  { key: 'baseUnit', label: 'Base Unit' },
  { key: 'defaultDensityKgM3', label: 'Default Density (kg/m³)' },
  { key: 'displayOrder', label: 'Display Order' },
  { key: 'description', label: 'Description' },
  { key: 'status', label: 'Status' },
]

function ProductMaster({ loggedInUser }) {
  const confirm = useConfirm()
  const { hasPermission } = usePermissions(loggedInUser)
  const canCreate = hasPermission('Create Product')
  const canEdit = hasPermission('Edit Product')
  const canDelete = hasPermission('Delete Product')
  const canView = hasPermission('View Product')

  const [items, setItems] = useState([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [form, setForm] = useState(emptyForm)
  const [formError, setFormError] = useState('')
  const [saving, setSaving] = useState(false)
  const [page, setPage] = useState(1)
  const pageSize = usePageSize()

  const load = useCallback(async () => {
    if (!canView) return
    setLoading(true)
    setError('')
    try {
      const rows = await getProducts()
      setItems(rows)
    } catch (loadError) {
      setError(loadError.message || 'Unable to load the product master.')
    } finally {
      setLoading(false)
    }
  }, [canView])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load()
  }, [load])

  const filters = useDataFilters(items, COLUMNS, { module: MODULE })
  const visibleRows = paginateRows(filters.filteredRows, page, pageSize)
  const activeCount = useMemo(
    () => items.filter((item) => String(item.status).toLowerCase() === 'active').length,
    [items]
  )

  const openCreate = () => {
    setError('')
    setSuccess('')
    setEditing(null)
    setForm(emptyForm)
    setFormError('')
    setFormOpen(true)
    logUiAction(MODULE, 'Open Create Product Dialog')
  }

  const openEdit = (item) => {
    setError('')
    setSuccess('')
    setEditing(item)
    setForm({
      productCode: item.productCode || '',
      productName: item.productName || '',
      productCategory: item.productCategory || 'Hydrocarbon',
      baseUnit: item.baseUnit || 'BBL',
      defaultDensityKgM3: item.defaultDensityKgM3 ?? '',
      displayOrder: item.displayOrder ?? 0,
      description: item.description || '',
      status: item.status || 'Active',
    })
    setFormError('')
    setFormOpen(true)
    logUiAction(MODULE, 'Open Edit Product Dialog', { id: item.id })
  }

  const closeForm = () => {
    setFormOpen(false)
    setEditing(null)
    setFormError('')
  }

  const setField = (key, value) => {
    setForm((current) => ({ ...current, [key]: value }))
    setFormError('')
  }

  const handleSubmit = async (event) => {
    event.preventDefault()
    if (!(editing ? canEdit : canCreate)) {
      setFormError(`You do not have permission to ${editing ? 'edit' : 'create'} products.`)
      return
    }
    if (!String(form.productCode).trim() || !String(form.productName).trim()) {
      setFormError('Product code and product name are required.')
      return
    }
    if (form.defaultDensityKgM3 !== '' && Number(form.defaultDensityKgM3) <= 0) {
      setFormError('Default density must be greater than zero when provided.')
      return
    }
    setSaving(true)
    setFormError('')
    try {
      if (editing) {
        await updateProduct(editing.id, form)
        setSuccess(`Product "${form.productName}" updated.`)
        logUiAction(MODULE, 'Update Product', { id: editing.id, productCode: form.productCode })
      } else {
        await createProduct(form)
        setSuccess(`Product "${form.productName}" created and available in every product dropdown.`)
        logUiAction(MODULE, 'Create Product', { productCode: form.productCode })
      }
      closeForm()
      await load()
    } catch (saveError) {
      setFormError(saveError.message || 'Unable to save the product.')
    } finally {
      setSaving(false)
    }
  }

  const handleDelete = async (item) => {
    if (!canDelete) return
    const confirmed = await confirm({
      title: 'Delete Product',
      message: `Delete "${item.productName}"? Products used by existing tickets cannot be deleted — set them to Inactive instead.`,
      confirmLabel: 'Delete',
      tone: 'danger',
    })
    if (!confirmed) return
    setError('')
    setSuccess('')
    try {
      await deleteProduct(item.id)
      invalidateProductOptions()
      setSuccess(`Product "${item.productName}" deleted.`)
      logUiAction(MODULE, 'Delete Product', { id: item.id })
      await load()
    } catch (deleteError) {
      setError(deleteError.message || 'Unable to delete the product.')
    }
  }

  // Single default product: preloaded into the Product field of every
  // brand-new entry form. Exactly one product can hold the flag at a time.
  const handleSetDefault = async (item) => {
    if (!canEdit) return
    const makingDefault = !item.isDefault
    setError('')
    setSuccess('')
    try {
      await setProductDefault(item.id, makingDefault)
      setSuccess(
        makingDefault
          ? `Product "${item.productName}" is now the default — it pre-fills the Product field on new entry forms.`
          : `Default product cleared — entry forms will open without a preloaded product.`
      )
      logUiAction(MODULE, makingDefault ? 'Set Default Product' : 'Clear Default Product', {
        id: item.id,
        productName: item.productName,
      })
      await load()
    } catch (defaultError) {
      setError(defaultError.message || 'Unable to update the default product.')
    }
  }

  const importConfig = canCreate
    ? {
        fields: IMPORT_FIELDS,
        templateKey: 'product-master',
        onImportRow: async (record) => {
          await createProduct({
            productCode: record.productCode || record.productCode === 0 ? record.productCode : '',
            productName: record.productName || '',
            productCategory: record.productCategory || 'Hydrocarbon',
            baseUnit: record.baseUnit || 'BBL',
            defaultDensityKgM3: record.defaultDensityKgM3,
            displayOrder: record.displayOrder || 0,
            description: record.description || '',
            status: record.status || 'Active',
          })
        },
        onComplete: async () => {
          invalidateProductOptions()
          await load()
        },
      }
    : null

  if (!canView) {
    return (
      <div className="page">
        <AlertMessage tone="error" message="You do not have permission to view the product master." />
      </div>
    )
  }

  return (
    <div className="page">
      <PageHeader
        title="Product Master"
        description="Products available in every product dropdown across the application. Operational tickets store the selected product name. The product marked Default pre-fills the Product field on every new entry form — operators can still change it."
        count={`${items.length} Products · ${activeCount} Active`}
        actions={
          canCreate ? (
            <button type="button" className="btn-primary" onClick={openCreate}>
              <Icon name="plus" size={16} /> New Product
            </button>
          ) : null
        }
      />

      <AlertMessage tone="error" message={error} onDismiss={() => setError('')} />
      <AlertMessage tone="success" message={success} onDismiss={() => setSuccess('')} />

      <DataTableToolbar
        filters={filters}
        columns={COLUMNS}
        exportFileName="product-master"
        exportTitle="Product Master"
        module={MODULE}
        importConfig={importConfig}
        canImport={canCreate}
        searchPlaceholder="Search code, name or category…"
      />

      <div className="table-wrapper">
        <table>
          <thead>
            <tr>
              {COLUMNS.map((column) => (
                <th key={column.key}>{column.label}</th>
              ))}
              {(canEdit || canDelete) && <th>Actions</th>}
            </tr>
          </thead>
          <tbody>
            {visibleRows.map((item) => (
              <tr key={item.id}>
                <td>{item.productCode}</td>
                <td>
                  {item.productName}
                  {item.isDefault && (
                    <span className="default-product-badge" title="Preloads this product on new entry forms">
                      Default
                    </span>
                  )}
                </td>
                <td>{item.productCategory || '-'}</td>
                <td>{item.baseUnit || '-'}</td>
                <td>{item.defaultDensityKgM3 ?? '-'}</td>
                <td>{item.displayOrder}</td>
                <td>
                  <span className={`status-badge ${String(item.status).toLowerCase()}`}>{item.status}</span>
                </td>
                <td>{item.updatedBy || '-'}</td>
                {(canEdit || canDelete) && (
                  <td>
                    <div className="table-actions">
                      {canEdit && (
                        <button
                          type="button"
                          className={`btn-link${item.isDefault ? ' active' : ''}`}
                          onClick={() => handleSetDefault(item)}
                          title={
                            item.isDefault
                              ? 'Clear the default product (forms open without a preloaded product)'
                              : 'Preload this product on every new entry form'
                          }
                        >
                          {item.isDefault ? 'Clear default' : 'Set default'}
                        </button>
                      )}
                      {canEdit && (
                        <button type="button" className="btn-link" onClick={() => openEdit(item)}>
                          Edit
                        </button>
                      )}
                      {canDelete && (
                        <button type="button" className="btn-link danger" onClick={() => handleDelete(item)}>
                          Delete
                        </button>
                      )}
                    </div>
                  </td>
                )}
              </tr>
            ))}
            {!loading && visibleRows.length === 0 && (
              <tr>
                <td colSpan={COLUMNS.length + 1} className="empty-table">
                  No products match the current filters.
                </td>
              </tr>
            )}
            {loading && (
              <tr>
                <td colSpan={COLUMNS.length + 1} className="empty-table">
                  Loading products…
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <PaginationControls
        currentPage={page}
        totalRows={filters.filteredRows.length}
        onPageChange={setPage}
      />

      <FormDialog
        open={formOpen}
        title={editing ? 'Edit Product' : 'New Product'}
        description="The product name is what operational tickets and reports store. Density is optional and used for water/mass conversions."
        submitLabel={editing ? 'Update Product' : 'Save Product'}
        busy={saving}
        busyLabel="Saving…"
        error={formError}
        onDismissError={() => setFormError('')}
        onSubmit={handleSubmit}
        onCancel={closeForm}
      >
        <div>
          <label htmlFor="product-code">Product Code *</label>
          <input
            id="product-code"
            value={form.productCode}
            onChange={(event) => setField('productCode', event.target.value.toUpperCase())}
            maxLength={50}
            placeholder="e.g. CRUDE"
          />
        </div>
        <div>
          <label htmlFor="product-name">Product Name *</label>
          <input
            id="product-name"
            value={form.productName}
            onChange={(event) => setField('productName', event.target.value)}
            maxLength={150}
            placeholder="e.g. Crude Oil"
          />
        </div>
        <div>
          <label htmlFor="product-category">Category</label>
          <select
            id="product-category"
            value={form.productCategory}
            onChange={(event) => setField('productCategory', event.target.value)}
          >
            {CATEGORIES.map((category) => (
              <option key={category} value={category}>
                {category}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="product-unit">Base Unit</label>
          <select
            id="product-unit"
            value={form.baseUnit}
            onChange={(event) => setField('baseUnit', event.target.value)}
          >
            {UNITS.map((unit) => (
              <option key={unit} value={unit}>
                {unit}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="product-density">Default Density (kg/m³)</label>
          <input
            id="product-density"
            type="number"
            step="0.0001"
            value={form.defaultDensityKgM3}
            onChange={(event) => setField('defaultDensityKgM3', event.target.value)}
            placeholder="Water = 1000"
          />
        </div>
        <div>
          <label htmlFor="product-order">Display Order</label>
          <input
            id="product-order"
            type="number"
            value={form.displayOrder}
            onChange={(event) => setField('displayOrder', event.target.value)}
          />
        </div>
        <div>
          <label htmlFor="product-status">Status</label>
          <select
            id="product-status"
            value={form.status}
            onChange={(event) => setField('status', event.target.value)}
          >
            <option value="Active">Active</option>
            <option value="Inactive">Inactive</option>
          </select>
        </div>
        <div className="full-width-field">
          <label htmlFor="product-description">Description</label>
          <textarea
            id="product-description"
            rows={3}
            value={form.description}
            onChange={(event) => setField('description', event.target.value)}
          />
        </div>
      </FormDialog>
    </div>
  )
}

export default ProductMaster
