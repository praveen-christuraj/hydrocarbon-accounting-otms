import { useMemo } from 'react'
import useProductOptions from '../../hooks/useProductOptions'

/**
 * Product dropdown backed by the Configurations Product Master.
 *
 * Owner decision (2026-12-09): every place a user enters a product is a
 * dropdown fed from Configurations — no free-text products.
 *
 *   <ProductSelect
 *     name="productName"
 *     value={entry.productName}
 *     onChange={handleChange}          // receives { target: { name, value } }
 *     disabled={!canCreate}
 *   />
 *
 * Props
 *  - name          form field name used in the emitted synthetic event
 *  - value         current product name (stored value remains the name)
 *  - onChange      standard change handler (event-like) — or use onValueChange
 *  - allowAll      adds an "All products" empty option (filters)
 *  - includeInactive  also list inactive products (edit of a historical value)
 *  - placeholder   label for the empty option (default "Select product")
 *  - required      marks the field visually; the parent form still validates
 *  - legacyValues  extra values to keep selectable (historical free text)
 *
 * A value that exists in the data but not in the master is shown as a
 * "not in master" option so editing an old ticket never silently blanks the
 * product. The user can then pick a master product.
 */
function ProductSelect({
  id,
  name = 'productName',
  value = '',
  onChange,
  onValueChange,
  allowAll = false,
  includeInactive = false,
  placeholder,
  disabled = false,
  required = false,
  legacyValues = [],
  className = '',
}) {
  const { products, loading, error } = useProductOptions({ includeInactive })
  const current = String(value ?? '')

  const options = useMemo(() => {
    const byName = new Map()
    products.forEach((product) => {
      byName.set(String(product.productName || '').trim().toLowerCase(), product)
    })
    const legacy = new Set(
      [...(legacyValues || []), current]
        .map((item) => String(item ?? '').trim())
        .filter((item) => item && !byName.has(item.toLowerCase()))
    )
    return {
      products,
      legacy: Array.from(legacy).sort((a, b) => a.localeCompare(b)),
    }
  }, [products, legacyValues, current])

  const handleChange = (event) => {
    const nextValue = event.target.value
    if (typeof onValueChange === 'function') onValueChange(nextValue)
    if (typeof onChange === 'function') {
      onChange({ target: { name, value: nextValue } })
    }
  }

  const emptyLabel = placeholder || (allowAll ? 'All products' : 'Select product')

  return (
    <>
      <select
        id={id}
        name={name}
        value={current}
        onChange={handleChange}
        disabled={disabled || loading}
        required={required}
        className={className}
        aria-label={name === 'productName' ? 'Product' : name}
      >
        <option value="">{loading ? 'Loading products…' : emptyLabel}</option>
        {options.products.map((product) => (
          <option key={product.id || product.productCode || product.productName} value={product.productName}>
            {product.productName}
            {product.status && product.status !== 'Active' ? ` (${product.status})` : ''}
          </option>
        ))}
        {options.legacy.map((item) => (
          <option key={`legacy-${item}`} value={item}>
            {item} (not in Product Master)
          </option>
        ))}
      </select>
      {error && <small className="field-error">{error}</small>}
      {!error && !loading && products.length === 0 && (
        <small>
          No product is configured. An administrator can add products under Configurations → Product Master.
        </small>
      )}
    </>
  )
}

export default ProductSelect
