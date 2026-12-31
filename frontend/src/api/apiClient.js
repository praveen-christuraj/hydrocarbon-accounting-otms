import {
  SESSION_EXPIRED_MESSAGE,
  clearAccessToken,
  getStoredAccessToken,
  isAccessTokenExpiringSoon,
  notifySessionExpired,
} from './authToken'
import { refreshAccessToken, waitForPendingTokenRefresh } from './authApi'
import { reportPossibleStaleBackend } from './backendBuild'

const configuredApiBaseUrl = String(import.meta.env.VITE_API_BASE_URL || '').trim().replace(/\/$/, '')
export const API_BASE_URL = configuredApiBaseUrl || (import.meta.env.PROD ? '/api' : 'http://127.0.0.1:8000')

if (import.meta.env.PROD && /^http:\/\//i.test(API_BASE_URL)) {
  throw new Error('VITE_API_BASE_URL must use HTTPS or a same-origin relative path in production')
}

const buildHeaders = (customHeaders = {}) => {
  const token = getStoredAccessToken()

  const headers = {
    ...customHeaders,
  }

  if (token) {
    headers.Authorization = `Bearer ${token}`
  }

  return headers
}

const readResponseData = async (response) => {
  const contentType = response.headers.get('content-type')

  if (contentType && contentType.includes('application/json')) {
    return response.json()
  }

  return null
}

const sanitizeErrorText = (value) =>
  Array.from(String(value ?? ''))
    .map((character) => {
      const code = character.charCodeAt(0)
      return code < 32 || code === 127 ? ' ' : character
    })
    .join('')
    .replace(/</g, '‹')
    .replace(/>/g, '›')
    .slice(0, 2000)

export const formatApiError = (data) => {
  if (!data) return 'API request failed'
  let message
  if (typeof data.detail === 'string') message = sanitizeErrorText(data.detail)
  else if (Array.isArray(data.detail)) message = sanitizeErrorText(data.detail.map(d => d?.msg || '').join('; '))
  else if (data.detail && typeof data.detail === 'object') {
    // Structured API errors (for example PASSWORD_CHANGE_REQUIRED) carry a
    // human-readable message plus a machine-readable code.
    if (typeof data.detail.message === 'string') message = sanitizeErrorText(data.detail.message)
    else message = sanitizeErrorText(JSON.stringify(data.detail))
  } else {
    message = 'API request failed'
  }
  // The backend's unhandled-error handler returns a request id so support can
  // find the server log line. Surface it instead of dropping it.
  const requestId = typeof data.request_id === 'string' ? data.request_id.trim() : ''
  if (requestId && !message.includes(requestId)) {
    return `${message} (Request ID: ${sanitizeErrorText(requestId)})`
  }
  return message
}

export const PASSWORD_CHANGE_REQUIRED_EVENT = 'hydrocarbon:password-change-required'

const notifyPasswordChangeRequired = (data) => {
  if (data?.detail?.code === 'PASSWORD_CHANGE_REQUIRED') {
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent(PASSWORD_CHANGE_REQUIRED_EVENT))
    }
    return true
  }
  return false
}

// Refresh single-flighting lives in authApi.refreshAccessToken (shared by
// every caller, including getCurrentUser and downloads). This module just
// awaits that shared promise; keeping a second dedup layer here would still
// allow getCurrentUser to race a retry with the same cookie.

// Bound every request so a slow/overloaded backend surfaces as a clear,
// actionable error instead of an indefinitely spinning page. Generous
// enough for report queries on a healthy server; downloads are untimed.
const REQUEST_TIMEOUT_MS = 60000

const fetchWithTimeout = async (url, options = {}, timeoutMs = REQUEST_TIMEOUT_MS) => {
  if (typeof AbortController === 'undefined') {
    return fetch(url, { credentials: 'include', ...options })
  }

  const controller = new AbortController()
  const cancel = () => controller.abort()
  if (options.signal?.aborted) cancel()
  else options.signal?.addEventListener('abort', cancel, { once: true })
  const timer = setTimeout(cancel, timeoutMs)

  try {
    return await fetch(url, { credentials: 'include', ...options, signal: controller.signal })
  } catch (error) {
    if (options.signal?.aborted) throw error
    if (error?.name === 'AbortError') {
      throw new Error(
        'The server took too long to respond. Check the operation status before retrying, particularly for backups and restores.',
        { cause: error }
      )
    }
    if (error instanceof TypeError) {
      throw new Error('Unable to reach the server. Check your connection and API configuration; for backup or restore operations, check the operation status before retrying.', { cause: error })
    }
    throw error
  } finally {
    options.signal?.removeEventListener('abort', cancel)
    clearTimeout(timer)
  }
}

const tryRefreshAndRetry = async (endpoint, options, timeoutMs) => {
  // refreshAccessToken single-flights across all callers, so parallel 401s
  // share one POST /auth/refresh instead of racing the same cookie.
  const refreshed = await refreshAccessToken()
  if (!refreshed) {
    // refreshAccessToken already cleared the token and notified listeners.
    throw new Error(SESSION_EXPIRED_MESSAGE)
  }

  // Retry original request with new token
  const retryResponse = await fetchWithTimeout(`${API_BASE_URL}${endpoint}`, {
    ...options,
    headers: buildHeaders(options.headers || {}),
  }, timeoutMs)

  const retryData = await readResponseData(retryResponse)
  if (!retryResponse.ok) {
    notifyPasswordChangeRequired(retryData)
    if (retryResponse.status === 401) {
      // The fresh token was still rejected (session revoked server-side).
      // Treat it as an expired session so App returns to login once instead
      // of every loader toasting the same failure.
      clearAccessToken()
      notifySessionExpired()
      throw new Error(SESSION_EXPIRED_MESSAGE)
    }
    throw new Error(formatApiError(retryData))
  }
  return retryData
}

const isPublicAuthEndpoint = (endpoint) =>
  endpoint.startsWith('/auth/login') ||
  endpoint.startsWith('/auth/2fa/verify') ||
  endpoint.startsWith('/auth/forgot-password') ||
  endpoint.startsWith('/auth/refresh') ||
  endpoint.startsWith('/auth/session') ||
  endpoint.startsWith('/health')

const prepareProtectedRequestToken = async (endpoint) => {
  if (isPublicAuthEndpoint(endpoint)) return
  await waitForPendingTokenRefresh()
  if (getStoredAccessToken() && isAccessTokenExpiringSoon()) {
    const refreshed = await refreshAccessToken()
    if (!refreshed) {
      throw new Error(SESSION_EXPIRED_MESSAGE)
    }
  }
}

export const apiRequest = async (endpoint, options = {}, timeoutMs = REQUEST_TIMEOUT_MS) => {
  await prepareProtectedRequestToken(endpoint)

  const response = await fetchWithTimeout(`${API_BASE_URL}${endpoint}`, {
    ...options,
    headers: buildHeaders(options.headers || {}),
  }, timeoutMs)

  const data = await readResponseData(response)

  if (!response.ok) {
    notifyPasswordChangeRequired(data)

    // On 401, try to silently refresh the token and retry once
    if (response.status === 401) {
      // Don't try refresh for auth endpoints themselves (prevent loops)
      if (!isPublicAuthEndpoint(endpoint)) {
        return tryRefreshAndRetry(endpoint, options, timeoutMs)
      }
      clearAccessToken()
    }

    // A 404 on a route this build ships almost always means the API process is
    // older than the frontend (a stale Docker image, or uvicorn from another
    // checkout). Confirm via /health and raise one banner instead of leaving
    // the user with a wall of console 404s. Never blocks the request.
    if (response.status === 404) {
      reportPossibleStaleBackend(endpoint, API_BASE_URL).catch(() => {})
    }

    const retryAfterHeader = response.headers.get('retry-after') || ''
    const retryAfter = /^\d+$/.test(retryAfterHeader) ? Number(retryAfterHeader) : Number.NaN
    const baseMessage = formatApiError(data)
    throw new Error(
      response.status === 429 && Number.isFinite(retryAfter) && retryAfter >= 0 && retryAfter <= 86400
        ? `${baseMessage} Please try again in about ${retryAfter} seconds.`
        : response.status === 429
          ? `${baseMessage} Please try again shortly.`
          : baseMessage
    )
  }

  return data
}

export const apiGet = async (endpoint, { signal } = {}) => {
  return apiRequest(endpoint, { signal })
}

export const apiPost = async (endpoint, body, timeoutMs) => {
  return apiRequest(endpoint, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(body),
  }, timeoutMs)
}

export const apiPut = async (endpoint, body, timeoutMs) => {
  return apiRequest(endpoint, {
    method: 'PUT',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(body),
  }, timeoutMs)
}

export const apiPatch = async (endpoint, body) => {
  return apiRequest(endpoint, {
    method: 'PATCH',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(body),
  })
}

export const apiDelete = async (endpoint) => {
  return apiRequest(endpoint, {
    method: 'DELETE',
  })
}

export const apiDownload = async (endpoint, filename) => {
  await prepareProtectedRequestToken(endpoint)
  const token = getStoredAccessToken()
  const response = await fetch(`${API_BASE_URL}${endpoint}`, {
    credentials: 'include',
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  })

  if (!response.ok) {
    // Auto-refresh for downloads too
    if (response.status === 401) {
      const refreshed = await refreshAccessToken()
      if (refreshed) {
        const newToken = getStoredAccessToken()
        const retryResponse = await fetch(`${API_BASE_URL}${endpoint}`, {
          credentials: 'include',
          headers: newToken ? { Authorization: `Bearer ${newToken}` } : {},
        })
        if (retryResponse.ok) {
          return handleDownloadBlob(retryResponse, filename)
        }
      }
      clearAccessToken()
      throw new Error(SESSION_EXPIRED_MESSAGE)
    }

    let message = 'Download failed'
    try {
      const errorData = await response.json()
      message = formatApiError(errorData)
    } catch {
      // Keep generic message for non-JSON errors.
    }
    throw new Error(message)
  }

  return handleDownloadBlob(response, filename)
}

const handleDownloadBlob = async (response, filename) => {
  const blob = await response.blob()
  const disposition = response.headers.get('content-disposition') || ''
  const match = disposition.match(/filename="?([^";]+)"?/i)
  const fileName = match?.[1] || filename
  const url = window.URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = fileName
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  window.URL.revokeObjectURL(url)
}
