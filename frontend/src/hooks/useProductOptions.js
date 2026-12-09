import { useCallback, useEffect, useState } from 'react'
import { getProductOptions } from '../api/productApi'

/**
 * Loads the Configurations product master for any product dropdown.
 *
 *   const { products, loading, error, reload } = useProductOptions()
 *
 * The API client caches the option list for the session; mutations in the
 * Product Master invalidate it. A page may pass `reload()` after importing.
 */
export default function useProductOptions({ includeInactive = false } = {}) {
  const [products, setProducts] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async (force = false) => {
    try {
      setLoading(true)
      setError('')
      const rows = await getProductOptions({ force })
      setProducts(
        includeInactive
          ? rows
          : rows.filter((row) => String(row.status || 'Active').toLowerCase() !== 'inactive')
      )
    } catch (loadError) {
      setError(loadError.message || 'Unable to load products')
      setProducts([])
    } finally {
      setLoading(false)
    }
  }, [includeInactive])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load(false)
  }, [load])

  return { products, loading, error, reload: () => load(true) }
}
