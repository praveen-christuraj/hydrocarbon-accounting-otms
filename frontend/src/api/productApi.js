import { apiDelete, apiGet, apiPost, apiPut } from './apiClient'

/**
 * Product master (Configurations).
 *
 * Every product input in the application is a dropdown sourced from this
 * master. The API stores the product NAME because that is the value the
 * operational tables have always held (`product_name`).
 */

const convertFromApi = (item) => ({
  id: item.id,
  productCode: item.product_code || '',
  productName: item.product_name || '',
  productCategory: item.product_category || '',
  baseUnit: item.base_unit || 'BBL',
  defaultDensityKgM3: item.default_density_kg_m3,
  displayOrder: item.display_order ?? 0,
  description: item.description || '',
  status: item.status || 'Active',
  isDefault: Boolean(item.is_default),
  createdBy: item.created_by || '',
  updatedBy: item.updated_by || '',
  createdAt: item.created_at,
  updatedAt: item.updated_at,
})

const convertToApi = (item) => ({
  product_code: String(item.productCode || '').trim().toUpperCase(),
  product_name: String(item.productName || '').trim(),
  product_category: String(item.productCategory || 'Hydrocarbon').trim(),
  base_unit: String(item.baseUnit || 'BBL').trim().toUpperCase(),
  default_density_kg_m3:
    item.defaultDensityKgM3 === '' || item.defaultDensityKgM3 === null || item.defaultDensityKgM3 === undefined
      ? null
      : Number(item.defaultDensityKgM3),
  display_order: Number(item.displayOrder || 0),
  description: item.description ? String(item.description).trim() : null,
  status: item.status || 'Active',
})

export const getProducts = async (filters = {}) => {
  const params = new URLSearchParams()
  if (filters.status) params.append('status', filters.status)
  if (filters.searchText) params.append('search_text', filters.searchText)
  if (filters.productCategory) params.append('product_category', filters.productCategory)
  const query = params.toString()
  const data = await apiGet(query ? `/products?${query}` : '/products')
  return (data || []).map(convertFromApi)
}

let optionsPromise = null
let optionsCache = []

export const getProductOptions = async ({ force = false } = {}) => {
  if (!force && optionsCache.length) return optionsCache
  if (!force && optionsPromise) return optionsPromise
  optionsPromise = apiGet('/products/options')
    .then((data) => {
      optionsCache = (data || []).map(convertFromApi)
      return optionsCache
    })
    .finally(() => {
      optionsPromise = null
    })
  return optionsPromise
}

export const invalidateProductOptions = () => {
  optionsCache = []
  optionsPromise = null
}

/**
 * Set (or clear) a product as the single application default product.
 * Entry pages preload it into the Product field of a brand-new form; the
 * user can still change the preloaded value before saving.
 */
export const setProductDefault = async (productId, isDefault = true) => {
  const data = await apiPost(`/products/${productId}/default`, { is_default: isDefault })
  invalidateProductOptions()
  return convertFromApi(data)
}

export const createProduct = async (product) => {
  const data = await apiPost('/products', convertToApi(product))
  invalidateProductOptions()
  return convertFromApi(data)
}

export const updateProduct = async (productId, product) => {
  const data = await apiPut(`/products/${productId}`, convertToApi(product))
  invalidateProductOptions()
  return convertFromApi(data)
}

export const deleteProduct = async (productId) => {
  const result = await apiDelete(`/products/${productId}`)
  invalidateProductOptions()
  return result
}
