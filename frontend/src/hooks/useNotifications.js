import { useCallback, useEffect, useState } from 'react'
import { useApi } from './useApi'
import { useAuth } from './useAuth'

// Polling, not a websocket — this app has no real-time infra, and a 30s poll
// is plenty responsive for things like "a new enrollment was assigned to you"
// without adding a server push channel just for the notification bell.
const POLL_INTERVAL_MS = 30000

export function useNotifications() {
  const { auth } = useAuth()
  const api = useApi()
  const [items, setItems] = useState([])
  const [loading, setLoading] = useState(true)

  const refresh = useCallback(() => {
    if (!auth?.token) {
      setItems([])
      setLoading(false)
      return
    }
    return api('/api/notifications/')
      .then((rows) => setItems(rows))
      .catch(() => setItems([]))
      .finally(() => setLoading(false))
  }, [auth?.token, api])

  useEffect(() => {
    setLoading(true)
    refresh()
    const interval = setInterval(refresh, POLL_INTERVAL_MS)
    return () => clearInterval(interval)
  }, [refresh])

  const markRead = useCallback(
    (id) => {
      setItems((prev) => prev.map((item) => (item.id === id ? { ...item, is_read: true } : item)))
      api(`/api/notifications/${id}/mark-read/`, { method: 'POST' }).catch(() => {})
    },
    [api],
  )

  const markAllRead = useCallback(() => {
    setItems((prev) => prev.map((item) => ({ ...item, is_read: true })))
    api('/api/notifications/mark-all-read/', { method: 'POST' }).catch(() => {})
  }, [api])

  const count = items.filter((item) => !item.is_read).length

  return { items, count, loading, markRead, markAllRead }
}
