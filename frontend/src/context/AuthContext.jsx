import { createContext, useCallback, useContext, useEffect, useState } from 'react'
import api from '../api'

const AuthContext = createContext(null)
const SESSION_IDLE_MS = 15 * 60 * 1000
const REFRESH_THROTTLE_MS = 60 * 1000
const REMEMBER_KEY = 'hrms_remember'

function persistNativeSession() {
  try {
    if (window.HRMSAndroid?.persistSession) window.HRMSAndroid.persistSession()
  } catch { /* native bridge is only available in the Android app */ }
}

function defaultRemember() {
  const saved = localStorage.getItem(REMEMBER_KEY)
  if (saved !== null) return saved === '1'
  // The native Android wrapper defaults to a remembered session for app-like UX.
  return typeof navigator !== 'undefined' && /HRMSAndroid/i.test(navigator.userAgent)
}

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null)
  const [loading, setLoading] = useState(true)
  const [remember, setRemember] = useState(() => defaultRemember())

  useEffect(() => {
    // Remove any legacy token left from the previous localStorage auth scheme.
    localStorage.removeItem('hrms_token')
    api.get('/auth/me')
      .then((res) => setUser(res.data))
      .catch(() => setUser(null))
      .finally(() => setLoading(false))
  }, [])

  const login = async (username, password, shouldRemember = false) => {
    const res = await api.post('/auth/login', { username, password, remember: Boolean(shouldRemember) })
    const remembered = Boolean(res.data?.remember)
    localStorage.setItem(REMEMBER_KEY, remembered ? '1' : '0')
    localStorage.setItem('hrms_last_username', username)
    setRemember(remembered)
    setUser(res.data.user)
    persistNativeSession()
    return res.data.user
  }

  const logout = useCallback(async () => {
    try {
      await api.post('/auth/logout')
    } catch {
      // Cookie expiry/server-side logout still applies; clear client state anyway.
    }
    localStorage.removeItem('hrms_token')
    localStorage.removeItem(REMEMBER_KEY)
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
      if (remember) return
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
        api.post('/auth/refresh', { remember })
          .then((res) => { if (res.data?.user) { setUser(res.data.user); persistNativeSession() } })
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
  }, [user?.id, logout, remember])

  const refreshUser = async () => {
    try {
      const res = await api.get('/auth/me')
      setUser(res.data)
      return res.data
    } catch { return null }
  }

  const has = (...codes) => Boolean(user && codes.some((code) => user.permissions.includes(code)))

  return (
    <AuthContext.Provider value={{ user, loading, login, logout, has, refreshUser, setUser, remember, defaultRemember }}>
      {children}
    </AuthContext.Provider>
  )
}

export const useAuth = () => useContext(AuthContext)
