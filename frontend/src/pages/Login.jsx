import { useState } from 'react'
import { Navigate, useNavigate } from 'react-router-dom'
import {
  ArrowRight, BarChart3, Eye, EyeOff, Fingerprint, Lock, ShieldCheck, User, Wallet,
} from 'lucide-react'
import { useAuth } from '../context/AuthContext'
import { Notice } from '../components/ui'
import { APP_BRAND, COPYRIGHT_NOTICE, INSTITUTION_NAME } from '../branding'

export default function Login() {
  const { user, login, defaultRemember } = useAuth()
  const navigate = useNavigate()
  const [form, setForm] = useState(() => ({
    username: localStorage.getItem('hrms_last_username') || '', password: '',
  }))
  const [remember, setRemember] = useState(() => defaultRemember())
  const [showPassword, setShowPassword] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  if (user) return <Navigate to="/" replace />

  const submit = async (event) => {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const loggedIn = await login(form.username, form.password, remember)
      const roles = loggedIn.effective_roles || loggedIn.roles || []
      navigate(roles.length === 1 && roles[0].name === 'Employee' ? '/portal' : '/', { replace: true })
    } catch (err) {
      setError(err.response?.data?.detail || 'Unable to sign in')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="login-page">
      <div className="login-left">
        <div className="login-brand">
          <span className="logo-mark"><Eye size={24} aria-hidden="true" /></span>
          <div>
            <strong>{APP_BRAND}</strong>
            <small>{INSTITUTION_NAME}</small>
          </div>
        </div>
        <div className="login-hero">
          <h1>Clearer people operations for exceptional eye care.</h1>
          <p>Secure HR operations for {INSTITUTION_NAME}. Manage attendance, leave, payroll and staff records from one calm, connected workspace.</p>
          <div className="login-features">
            <span><Fingerprint size={13} aria-hidden="true" /> Biometric attendance</span>
            <span><BarChart3 size={13} aria-hidden="true" /> Live workforce insights</span>
            <span><Wallet size={13} aria-hidden="true" /> Payroll &amp; payslips</span>
            <span><ShieldCheck size={13} aria-hidden="true" /> Role-based security</span>
          </div>
        </div>
        <div className="login-orb" aria-hidden="true"><Eye size={118} strokeWidth={1} aria-hidden="true" /></div>
        <small>{COPYRIGHT_NOTICE}</small>
      </div>
      <div className="login-right">
        <div className="login-mobile-brand">
          <span className="logo-mark"><Eye size={22} aria-hidden="true" /></span>
          <div>
            <strong>{APP_BRAND}</strong>
            <small>{INSTITUTION_NAME}</small>
          </div>
        </div>
        <div className="login-card">
          <div className="login-card-head">
            <span className="login-eyebrow"><ShieldCheck size={13} aria-hidden="true" /> Secure staff portal</span>
            <h2>Welcome back</h2>
            <p>Sign in to your {APP_BRAND} account to continue.</p>
          </div>
          <Notice type="error">{error}</Notice>
          <form onSubmit={submit}>
            <div className="login-field">
              <label htmlFor="login-username">Username</label>
              <div className="login-input">
                <User size={16} aria-hidden="true" />
                <input
                  id="login-username"
                  autoCapitalize="none"
                  autoCorrect="off"
                  spellCheck={false}
                  autoFocus
                  value={form.username}
                  onChange={(e) => setForm({ ...form, username: e.target.value })}
                  placeholder="Enter your username"
                  autoComplete="username"
                  required
                />
              </div>
            </div>
            <div className="login-field">
              <label htmlFor="login-password">Password</label>
              <div className="login-input">
                <Lock size={16} aria-hidden="true" />
                <input
                  id="login-password"
                  type={showPassword ? 'text' : 'password'}
                  value={form.password}
                  onChange={(e) => setForm({ ...form, password: e.target.value })}
                  placeholder="Enter your password"
                  autoComplete="current-password"
                  required
                />
                <button
                  type="button"
                  className="login-eye"
                  onClick={() => setShowPassword((visible) => !visible)}
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  title={showPassword ? 'Hide password' : 'Show password'}
                >
                  {showPassword ? <EyeOff size={16} aria-hidden="true" /> : <Eye size={16} aria-hidden="true" />}
                </button>
              </div>
            </div>
            <label className="login-remember">
              <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} />
              <span>
                <strong>Keep me signed in</strong>
                <small>Recommended for the Android app · don't use on shared computers</small>
              </span>
            </label>
            <button className="btn btn-primary login-submit" disabled={busy} aria-busy={busy}>
              {busy ? 'Signing in…' : <>Sign in <ArrowRight size={16} aria-hidden="true" /></>}
            </button>
          </form>
          <div className="login-trust">
            <ShieldCheck size={15} aria-hidden="true" />
            <span>{remember
              ? 'Remembered session · stays signed in on this device for up to 30 days'
              : 'Encrypted session · automatically locks after 15 minutes of inactivity'}</span>
          </div>
        </div>
        <div className="login-mobile-copyright">{COPYRIGHT_NOTICE}</div>
      </div>
    </div>
  )
}
