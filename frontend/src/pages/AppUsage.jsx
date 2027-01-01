import { useCallback, useEffect, useState } from 'react'
import { Activity, Clock3, Globe, LogIn, RefreshCw, Smartphone, Users } from 'lucide-react'
import {
  Area, AreaChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts'
import api, { errorMessage } from '../api'
import { Badge, Card, DataTable, Notice, PageHead, SearchableSelect, Stat } from '../components/ui'

const RANGE_OPTIONS = [
  { value: 7, label: 'Last 7 days' },
  { value: 30, label: 'Last 30 days' },
  { value: 90, label: 'Last 90 days' },
]

function platformBadge(platform) {
  if (platform === 'android') return <Badge status="approved">Android app</Badge>
  if (platform === 'web') return <Badge status="info">Web</Badge>
  return <span className="muted">—</span>
}

function formatDateTime(value) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString(undefined, {
    day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit',
  })
}

function formatDate(value) {
  if (!value) return '—'
  return new Date(value).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
}

function PlatformCard({ title, subtitle, icon, tone, stats }) {
  const rows = [
    ['Logins today', stats.logins_today],
    ['Logins · 7 days', stats.logins_7d],
    ['Logins · 30 days', stats.logins_30d],
    ['Active users today', stats.users_today],
    ['Active users · 7 days', stats.users_7d],
    ['Active users · 30 days', stats.users_30d],
  ]
  return (
    <Card title={title} subtitle={subtitle}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 14, marginBottom: 16 }}>
        <div className="kpi-icon" style={{ background: tone.bg, color: tone.fg }}>{icon}</div>
        <div>
          <div style={{ fontSize: 30, fontWeight: 800, lineHeight: 1, color: '#0f172a' }}>{stats.logins_30d}</div>
          <div className="muted" style={{ fontSize: 11, marginTop: 4 }}>logins in last 30 days</div>
        </div>
      </div>
      <div style={{ display: 'grid', gap: 7 }}>
        {rows.map(([label, value]) => (
          <div key={label} style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 10px', background: '#f8fafc', borderRadius: 8, fontSize: 12.5 }}>
            <span style={{ color: '#64748b' }}>{label}</span>
            <strong style={{ color: '#0f172a' }}>{value}</strong>
          </div>
        ))}
      </div>
    </Card>
  )
}

export default function AppUsage() {
  const [data, setData] = useState(null)
  const [days, setDays] = useState(30)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(() => {
    setBusy(true)
    api.get(`/system/app-usage?days=${days}`)
      .then((response) => {
        setData(response.data)
        setError('')
      })
      .catch((err) => setError(errorMessage(err)))
      .finally(() => setBusy(false))
  }, [days])

  useEffect(() => { load() }, [load])

  const totals = data?.totals || {}
  const hasTrend = (data?.trend || []).some((day) => day.total_users > 0 || day.web_logins > 0 || day.android_logins > 0)

  return (
    <>
      <PageHead
        title="App usage"
        subtitle="Admin-only statistics for Web and Android app usage"
        actions={(
          <div className="row-actions">
            <SearchableSelect
              value={days}
              onChange={(value) => setDays(Number(value) || 30)}
              options={RANGE_OPTIONS}
              clearable={false}
              style={{ width: 150 }}
            />
            <button className="btn btn-outline" onClick={load} disabled={busy}>
              <RefreshCw size={15} /> Refresh
            </button>
          </div>
        )}
      />
      <Notice type="error">{error}</Notice>

      {!data ? <div className="loader">Loading app usage…</div> : (
        <>
          <div className="grid grid-4" style={{ marginBottom: 16 }}>
            <Stat icon={<Activity size={20} />} label="Active now" value={totals.active_now} foot="Activity in last 15 minutes" color="#16a34a" />
            <Stat icon={<LogIn size={20} />} label="Logged in today" value={totals.users_logged_in_today} foot={`${totals.users_active_today} active today`} color="#0F766E" />
            <Stat icon={<Users size={20} />} label="Logged in · 7 days" value={totals.users_logged_in_7d} foot={`${totals.users_active_7d} active`} color="#0284c7" />
            <Stat icon={<Users size={20} />} label="Logged in · 30 days" value={totals.users_logged_in_30d} foot={`${totals.active_accounts} of ${totals.total_accounts} accounts active`} color="#d97706" />
          </div>

          <div className="grid grid-2" style={{ marginBottom: 16 }}>
            <PlatformCard
              title="Web browser"
              subtitle="Desktop and mobile browser sessions"
              icon={<Globe size={21} />}
              tone={{ bg: '#ECFDF5', fg: '#0F766E' }}
              stats={data.platforms.web}
            />
            <PlatformCard
              title="Android app"
              subtitle="Vittala HRMS Android WebView app"
              icon={<Smartphone size={21} />}
              tone={{ bg: '#FFF7ED', fg: '#C2410C' }}
              stats={data.platforms.android}
            />
          </div>

          <Card
            title={`Daily app usage — last ${days} days`}
            subtitle="Unique active users and logins by platform"
            style={{ marginBottom: 16 }}
          >
            {!hasTrend ? (
              <Notice type="info">No app usage has been recorded yet. Logins from now on will appear here.</Notice>
            ) : (
              <div style={{ height: 300 }}>
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart data={data.trend} margin={{ top: 8, right: 16, left: 0, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#e2e8f0" />
                    <XAxis dataKey="label" axisLine={false} tickLine={false} tick={{ fontSize: 11, fill: '#64748b' }} />
                    <YAxis allowDecimals={false} axisLine={false} tickLine={false} tick={{ fontSize: 11, fill: '#64748b' }} />
                    <Tooltip contentStyle={{ borderRadius: 8, border: '1px solid #e2e8f0', fontSize: 12 }} />
                    <Legend />
                    <Area type="monotone" dataKey="web_users" name="Web users" stroke="#0F766E" fill="#14B8A6" fillOpacity={0.18} strokeWidth={2} />
                    <Area type="monotone" dataKey="android_users" name="Android users" stroke="#D97706" fill="#F59E0B" fillOpacity={0.18} strokeWidth={2} />
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            )}
          </Card>

          <Card title={`User activity (${data.users.length})`} subtitle="Last login, platform and recent activity per user">
            <DataTable rows={data.users} emptyText="No users found" columns={[
              { label: 'User', render: (r) => <><span className="strong">{r.full_name || r.username}</span><span className="sub">@{r.username}</span></> },
              { label: 'Employee', render: (r) => r.employee_code || '—' },
              { label: 'Roles', render: (r) => r.roles?.length ? r.roles.join(', ') : '—' },
              { label: 'Status', render: (r) => <Badge status={r.is_active ? 'active' : 'inactive'}>{r.is_active ? 'Active' : 'Inactive'}</Badge> },
              { label: 'Last login', render: (r) => formatDateTime(r.last_login) },
              { label: 'Platform', render: (r) => platformBadge(r.last_login_platform) },
              { label: 'Last active', render: (r) => <span>{formatDateTime(r.last_seen_at)}{r.last_seen_platform ? <> · {platformBadge(r.last_seen_platform)}</> : null}</span> },
              { label: 'Web logins · 30d', render: (r) => r.web_logins_30d },
              { label: 'Android logins · 30d', render: (r) => r.android_logins_30d },
            ]} />
          </Card>

          <div className="muted" style={{ fontSize: 11.5, marginTop: 12, lineHeight: 1.6 }}>
            <Clock3 size={13} style={{ verticalAlign: -2, marginRight: 4 }} />
            Platform tracking begins from {formatDate(data.tracking_since)}. Past logins before tracking cannot be split into Web or Android.
            Android app logins are detected from the HRMS Android app user agent; all other browsers are counted as Web.
          </div>
        </>
      )}
    </>
  )
}
