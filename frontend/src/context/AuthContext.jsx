import { createContext, useCallback, useContext, useEffect, useState } from 'react'
import api from '../api'

const AuthContext = createContext(null)
const SESSION_IDLE_MS = 15 * 60 * 1000
const REFRESH_THROTTLE_MS = 60 * 1000

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    // Remove any legacy token left from the previous localStorage auth scheme.
    localStorage.removeItem('hrms_token')
    api.get('/auth/me')
      .then((res) => setUser(res.data))
      .catch(() => setUser(null))
      .finally(() => setLoading(false))
  }, [])

  const login = async (username, password) => {
    const res = await api.post('/auth/login', { username, password })
    setUser(res.data.user)
    return res.data.user
  }

  const logout = useCallback(async () => {
    try {
      await api.post('/auth/logout')
    } catch {
      // Cookie expiry/server-side logout still applies; clear client state anyway.
    }
    localStorage.removeItem('hrms_token')
    setUser(null)
  }, [])

  useEffect(() => {
    if (!user) return undefined
    let idleTimer
    let lastReset = 0
    let lastRefresh = Date.now()
    let refreshing = false

    const resetTimer = () => {
      clearTimeout(idleTimer)
      idleTimer = setTimeout(() => { logout() }, SESSION_IDLE_MS)
    }

    const onActivity = () => {
      const now = Date.now()
      if (now - lastReset < 1000) return
      lastReset = now
      resetTimer()
      if (now - lastRefresh > REFRESH_THROTTLE_MS && !refreshing) {
        lastRefresh = now
        refreshing = true
        api.post('/auth/refresh')
          .then((res) => { if (res.data?.user) setUser(res.data.user) })
          .catch((err) => { if (err.response?.status === 401) setUser(null) })
          .finally(() => { refreshing = false })
      }
    }

    const events = ['mousedown', 'mousemove', 'keydown', 'scroll', 'touchstart']
    events.forEach((name) => window.addEventListener(name, onActivity, { passive: true }))
    resetTimer()
    return () => {
      clearTimeout(idleTimer)
      events.forEach((name) => window.removeEventListener(name, onActivity))
    }
  }, [user?.id, logout])

  const refreshUser = async () => {
    try {
      const res = await api.get('/auth/me')
      setUser(res.data)
      return res.data
    } catch { return null }
  }

  const has = (...codes) => Boolean(user && codes.some((code) => user.permissions.includes(code)))

  return (
    <AuthContext.Provider value={{ user, loading, login, logout, has, refreshUser, setUser }}>
      {children}
    </AuthContext.Provider>
  )
}

export const useAuth = () => useContext(AuthContext)
