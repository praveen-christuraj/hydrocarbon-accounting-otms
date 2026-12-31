import { useCallback, useEffect, useRef } from 'react'

// One controller per list, never shared with mutations or other mounted pages.
// Callers also check signal.aborted before committing parsed results.
export default function useLatestRead() {
  const pending = useRef(null)
  const cancelRead = useCallback(() => pending.current?.abort(), [])
  useEffect(() => cancelRead, [cancelRead])

  const beginRead = useCallback(() => {
    cancelRead()
    pending.current = new AbortController()
    return pending.current.signal
  }, [cancelRead])

  return { beginRead, cancelRead }
}
