import { useEffect, useState } from 'react'
import { getProductOptions } from '../api/productApi'

/**
 * The Product Master product flagged as the default (`is_default`).
 *
 * Entry pages preload it into the Product field of a brand-new form so the
 * operator starts from the configured product; the dropdown stays editable
 * and the user can change the preloaded value before saving.
 *
 *   const { productName, loaded } = useDefaultProduct()
 *
 * Returns an empty `productName` until the option list resolves (or when no
 * default is configured) — callers must keep the form's own value when it is
 * already set.
 */
export default function useDefaultProduct() {
  const [productName, setProductName] = useState('')
  const [loaded, setLoaded] = useState(false)

  useEffect(() => {
    let active = true
    getProductOptions()
      .then((rows) => {
        if (!active) return
        const match = (rows || []).find((row) => row.isDefault)
        setProductName(match ? String(match.productName || '').trim() : '')
        setLoaded(true)
      })
      .catch(() => {
        // No default is better than a broken entry form.
        if (active) setLoaded(true)
      })
    return () => {
      active = false
    }
  }, [])

  return { productName, loaded }
}
