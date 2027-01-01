import { useCallback, useEffect, useState } from 'react'
import { Mail, Pencil, Play, Plus, RefreshCw, Trash2 } from 'lucide-react'
import api, { errorMessage } from '../api'
import { Badge, Card, DataTable, Field, Modal, Notice, PageHead, SearchableSelect } from '../components/ui'

const EMPTY_SMTP = {
  host: '', port: 587, username: '', password: '', clear_password: false,
  from_email: '', from_name: 'Vittala HRMS', security: 'starttls', enabled: false,
}

const EMPTY_SCHEDULE = {
  id: null, name: '', report_key: 'daily_basic', format: 'xlsx',
  date_range: 'previous_day', recipients: '', frequency: 'daily',
  run_time: '08:00', weekday: 0, day_of_month: 1, filters: {}, enabled: true,
}

function formatDateTime(value) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString(undefined, {
    day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit',
  })
}

function cleanFilters(filters) {
  const cleaned = {}
  Object.entries(filters || {}).forEach(([key, value]) => {
    if (value !== '' && value !== null && value !== undefined) cleaned[key] = value
  })
  return cleaned
}

export default function EmailReports() {
  const [settings, setSettings] = useState(null)
  const [form, setForm] = useState(EMPTY_SMTP)
  const [testTo, setTestTo] = useState('')
  const [schedules, setSchedules] = useState([])
  const [options, setOptions] = useState(null)
  const [scheduleModal, setScheduleModal] = useState(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const load = useCallback(() => {
    api.get('/system/email/settings')
      .then((r) => {
        setSettings(r.data)
        setForm((prev) => ({ ...EMPTY_SMTP, ...prev, ...r.data, password: '', clear_password: false }))
      })
      .catch((err) => setError(errorMessage(err)))
    api.get('/system/email/schedules').then((r) => setSchedules(r.data)).catch((err) => setError(errorMessage(err)))
    api.get('/system/email/options').then((r) => setOptions(r.data)).catch((err) => setError(errorMessage(err)))
  }, [])

  useEffect(() => { load() }, [load])

  const saveSettings = async () => {
    setBusy('settings'); setError(''); setNotice('')
    try {
      const payload = {
        host: form.host,
        port: Number(form.port) || 587,
        username: form.username || '',
        from_email: form.from_email,
        from_name: form.from_name || 'Vittala HRMS',
        security: form.security || 'starttls',
        enabled: Boolean(form.enabled),
        clear_password: Boolean(form.clear_password),
      }
      if (form.password) payload.password = form.password
      const r = await api.put('/system/email/settings', payload)
      setSettings(r.data)
      setForm((prev) => ({ ...prev, ...r.data, password: '', clear_password: false }))
      setNotice('SMTP settings saved securely')
    } catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }

  const sendTest = async () => {
    setBusy('test'); setError(''); setNotice('')
    try {
      const r = await api.post('/system/email/test', { to: testTo })
      setNotice(r.data.message)
    } catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }

  const saveSchedule = async () => {
    setBusy('schedule'); setError(''); setNotice('')
    try {
      const payload = {
        name: scheduleModal.name,
        report_key: scheduleModal.report_key,
        format: scheduleModal.report_key === 'ready_reckoner' ? 'xlsx' : scheduleModal.format,
        date_range: scheduleModal.date_range,
        recipients: scheduleModal.recipients,
        frequency: scheduleModal.frequency,
        run_time: scheduleModal.run_time,
        weekday: scheduleModal.frequency === 'weekly' ? Number(scheduleModal.weekday) : null,
        day_of_month: scheduleModal.frequency === 'monthly' ? Number(scheduleModal.day_of_month) : null,
        filters: cleanFilters(scheduleModal.filters),
        enabled: Boolean(scheduleModal.enabled),
      }
      if (scheduleModal.id) await api.put(`/system/email/schedules/${scheduleModal.id}`, payload)
      else await api.post('/system/email/schedules', payload)
      setScheduleModal(null)
      setNotice('Report schedule saved')
      load()
    } catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }

  const runNow = async (row) => {
    setBusy(`run:${row.id}`); setError(''); setNotice('')
    try {
      const r = await api.post(`/system/email/schedules/${row.id}/run`)
      setNotice(`${row.name}: ${r.data.message}`)
      load()
    } catch (err) { setError(errorMessage(err)); load() } finally { setBusy('') }
  }

  const removeSchedule = async (row) => {
    if (!window.confirm(`Delete schedule "${row.name}"?`)) return
    setBusy(`delete:${row.id}`); setError(''); setNotice('')
    try {
      await api.delete(`/system/email/schedules/${row.id}`)
      setNotice('Schedule deleted')
      load()
    } catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }

  const openSchedule = (row) => {
    if (row) {
      setScheduleModal({
        ...EMPTY_SCHEDULE, ...row,
        weekday: row.weekday ?? 0,
        day_of_month: row.day_of_month ?? 1,
        filters: row.filters || {},
      })
    } else {
      setScheduleModal({
        ...EMPTY_SCHEDULE,
        report_key: options?.reports?.[0]?.id || 'daily_basic',
      })
    }
  }

  const settingBadge = () => {
    if (!settings?.configured) return <Badge status="inactive">Not configured</Badge>
    if (settings.enabled) return <Badge status="approved">Enabled</Badge>
    return <Badge status="pending">Configured · disabled</Badge>
  }

  const reportOptions = (options?.reports || []).map((item) => ({
    value: item.id, label: `${item.category} — ${item.name}`,
  }))
  const selectedReport = (options?.reports || []).find((item) => item.id === scheduleModal?.report_key)

  return (
    <>
      <PageHead
        title="Email reports"
        subtitle="Secure SMTP configuration and scheduled report delivery"
        actions={<button className="btn btn-outline" onClick={load}><RefreshCw size={15} /> Refresh</button>}
      />
      <Notice type="error">{error}</Notice>
      <Notice type="success">{notice}</Notice>

      <div style={{ marginBottom: 16 }}>
        <Card
          title="SMTP server configuration"
          subtitle="The SMTP password is stored encrypted and is never returned to the browser"
          actions={settingBadge()}
        >
          <div className="form-grid">
            <Field label="SMTP host">
              <input value={form.host} onChange={(e) => setForm({ ...form, host: e.target.value })} placeholder="smtp.gmail.com" />
            </Field>
            <Field label="Port">
              <input type="number" value={form.port} onChange={(e) => setForm({ ...form, port: e.target.value })} />
            </Field>
            <Field label="Security">
              <SearchableSelect
                value={form.security}
                onChange={(value) => setForm({ ...form, security: value })}
                options={[
                  { value: 'starttls', label: 'STARTTLS (port 587)' },
                  { value: 'ssl', label: 'SSL/TLS (port 465)' },
                  { value: 'none', label: 'No encryption (not recommended)' },
                ]}
                clearable={false}
              />
            </Field>
            <Field label="Username">
              <input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} placeholder="hr@example.com" autoComplete="off" />
            </Field>
            <Field
              label="Password"
              hint={settings?.has_password ? 'A password is stored securely. Leave blank to keep the existing password.' : 'No password stored yet.'}
            >
              <input
                type="password"
                value={form.password}
                onChange={(e) => setForm({ ...form, password: e.target.value })}
                placeholder={settings?.has_password ? '••••••••' : 'SMTP password'}
                autoComplete="new-password"
              />
            </Field>
            <Field label="From email">
              <input value={form.from_email} onChange={(e) => setForm({ ...form, from_email: e.target.value })} placeholder="hr@example.com" />
            </Field>
            <Field label="From name">
              <input value={form.from_name} onChange={(e) => setForm({ ...form, from_name: e.target.value })} />
            </Field>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, justifyContent: 'end' }}>
              <label className="field-inline" style={{ cursor: 'pointer' }}>
                <input type="checkbox" checked={Boolean(form.enabled)} onChange={(e) => setForm({ ...form, enabled: e.target.checked })} />
                Enable automatic email sending
              </label>
              {settings?.has_password && (
                <label className="field-inline" style={{ cursor: 'pointer', color: '#b91c1c' }}>
                  <input type="checkbox" checked={Boolean(form.clear_password)} onChange={(e) => setForm({ ...form, clear_password: e.target.checked })} />
                  Remove stored password
                </label>
              )}
            </div>
          </div>
          <div style={{ display: 'flex', gap: 10, marginTop: 14, flexWrap: 'wrap' }}>
            <button className="btn btn-primary" onClick={saveSettings} disabled={busy === 'settings'}>
              {busy === 'settings' ? 'Saving…' : 'Save SMTP settings'}
            </button>
          </div>
          <div style={{ marginTop: 18, paddingTop: 16, borderTop: '1px solid #e2e8f0' }}>
            <div className="form-grid">
              <Field label="Send test email to" full>
                <div className="toolbar" style={{ marginBottom: 0 }}>
                  <input type="email" value={testTo} onChange={(e) => setTestTo(e.target.value)} placeholder="admin@example.com" style={{ maxWidth: 360 }} />
                  <button className="btn btn-outline" onClick={sendTest} disabled={busy === 'test' || !testTo}>
                    <Mail size={15} /> {busy === 'test' ? 'Sending…' : 'Send test email'}
                  </button>
                </div>
              </Field>
            </div>
          </div>
        </Card>
      </div>

      <Card
        title={`Scheduled email reports (${schedules.length})`}
        subtitle="Reports are generated automatically and emailed as PDF, Excel or CSV attachments"
        actions={<button className="btn btn-primary btn-sm" onClick={() => openSchedule(null)}><Plus size={14} /> Add schedule</button>}
      >
        <DataTable rows={schedules} emptyText="No report schedules configured yet" columns={[
          { label: 'Schedule', render: (r) => <><span className="strong">{r.name}</span><span className="sub">{r.schedule_text}</span></> },
          { label: 'Report', render: (r) => <><span className="strong">{r.report_name}</span><span className="sub">{r.format.toUpperCase()} · {r.date_range_label}</span></> },
          { label: 'Recipients', render: (r) => <span style={{ fontSize: 12, color: '#475569' }}>{r.recipient_list.join(', ')}</span> },
          { label: 'Status', render: (r) => (
            <><Badge status={r.enabled ? 'approved' : 'inactive'}>{r.enabled ? 'Enabled' : 'Paused'}</Badge>
              {r.last_status && <span className="sub">Last: {r.last_status}{r.last_error ? ` — ${r.last_error}` : ''}</span>}</>
          ) },
          { label: 'Last run', render: (r) => formatDateTime(r.last_run_at) },
          { label: 'Actions', className: 'text-right', render: (r) => (
            <div className="row-actions" style={{ justifyContent: 'flex-end' }}>
              <button className="btn btn-outline btn-sm" disabled={busy === `run:${r.id}`} onClick={() => runNow(r)}><Play size={13} /> Run now</button>
              <button className="btn btn-outline btn-sm" onClick={() => openSchedule(r)}><Pencil size={13} /> Edit</button>
              <button className="btn btn-danger btn-sm btn-icon" onClick={() => removeSchedule(r)}><Trash2 size={14} /></button>
            </div>
          ) },
        ]} />
      </Card>

      <Modal
        open={!!scheduleModal}
        onClose={() => setScheduleModal(null)}
        title={scheduleModal?.id ? `Edit schedule — ${scheduleModal.name}` : 'Add report schedule'}
        width={760}
        footer={<><button className="btn btn-outline" onClick={() => setScheduleModal(null)}>Cancel</button><button className="btn btn-primary" onClick={saveSchedule} disabled={busy === 'schedule'}>{busy === 'schedule' ? 'Saving…' : 'Save schedule'}</button></>}
      >
        {scheduleModal && (
          <div className="form-grid">
            <Field label="Schedule name" full>
              <input value={scheduleModal.name} onChange={(e) => setScheduleModal({ ...scheduleModal, name: e.target.value })} placeholder="Daily attendance report" />
            </Field>
            <Field label="Report" full>
              <SearchableSelect
                value={scheduleModal.report_key}
                onChange={(value) => setScheduleModal({
                  ...scheduleModal,
                  report_key: value,
                  format: value === 'ready_reckoner' ? 'xlsx' : scheduleModal.format,
                })}
                options={reportOptions}
                clearable={false}
              />
              {selectedReport?.category && <span className="sub">{selectedReport.category} · {selectedReport.name}</span>}
            </Field>
            <Field label="Format">
              <SearchableSelect
                value={scheduleModal.format}
                onChange={(value) => setScheduleModal({ ...scheduleModal, format: value })}
                options={options?.formats || []}
                clearable={false}
                disabled={scheduleModal.report_key === 'ready_reckoner'}
              />
            </Field>
            <Field label="Date range">
              <SearchableSelect
                value={scheduleModal.date_range}
                onChange={(value) => setScheduleModal({ ...scheduleModal, date_range: value })}
                options={options?.date_ranges || []}
                clearable={false}
              />
            </Field>
            <Field label="Frequency">
              <SearchableSelect
                value={scheduleModal.frequency}
                onChange={(value) => setScheduleModal({ ...scheduleModal, frequency: value })}
                options={options?.frequencies || []}
                clearable={false}
              />
            </Field>
            <Field label="Run time (24h)">
              <input type="time" value={scheduleModal.run_time} onChange={(e) => setScheduleModal({ ...scheduleModal, run_time: e.target.value })} />
            </Field>
            {scheduleModal.frequency === 'weekly' && (
              <Field label="Weekday">
                <SearchableSelect
                  value={scheduleModal.weekday}
                  onChange={(value) => setScheduleModal({ ...scheduleModal, weekday: Number(value) })}
                  options={options?.weekdays || []}
                  clearable={false}
                />
              </Field>
            )}
            {scheduleModal.frequency === 'monthly' && (
              <Field label="Day of month" hint="Runs on the last day for shorter months">
                <input type="number" min="1" max="31" value={scheduleModal.day_of_month} onChange={(e) => setScheduleModal({ ...scheduleModal, day_of_month: e.target.value })} />
              </Field>
            )}
            <Field label="Recipients" full hint="Separate multiple emails with commas">
              <textarea rows="2" value={scheduleModal.recipients} onChange={(e) => setScheduleModal({ ...scheduleModal, recipients: e.target.value })} placeholder="hr@example.com, admin@example.com" />
            </Field>
            <Field label="Department filter">
              <SearchableSelect
                value={scheduleModal.filters?.department_id || ''}
                onChange={(value) => setScheduleModal({ ...scheduleModal, filters: { ...scheduleModal.filters, department_id: value } })}
                options={(options?.departments || []).map((item) => ({ value: item.id, label: item.name }))}
                placeholder="All departments"
              />
            </Field>
            <Field label="Designation filter">
              <SearchableSelect
                value={scheduleModal.filters?.designation_id || ''}
                onChange={(value) => setScheduleModal({ ...scheduleModal, filters: { ...scheduleModal.filters, designation_id: value } })}
                options={(options?.designations || []).map((item) => ({ value: item.id, label: item.name }))}
                placeholder="All designations"
              />
            </Field>
            <Field label="Location filter">
              <SearchableSelect
                value={scheduleModal.filters?.location_id || ''}
                onChange={(value) => setScheduleModal({ ...scheduleModal, filters: { ...scheduleModal.filters, location_id: value } })}
                options={(options?.locations || []).map((item) => ({ value: item.id, label: item.name }))}
                placeholder="All locations"
              />
            </Field>
            <Field label="Shift filter">
              <SearchableSelect
                value={scheduleModal.filters?.shift_id || ''}
                onChange={(value) => setScheduleModal({ ...scheduleModal, filters: { ...scheduleModal.filters, shift_id: value } })}
                options={(options?.shifts || []).map((item) => ({ value: item.id, label: item.name }))}
                placeholder="All shifts"
              />
            </Field>
            <div style={{ gridColumn: '1 / -1' }}>
              <label className="field-inline" style={{ cursor: 'pointer' }}>
                <input type="checkbox" checked={Boolean(scheduleModal.enabled)} onChange={(e) => setScheduleModal({ ...scheduleModal, enabled: e.target.checked })} />
                Schedule enabled
              </label>
            </div>
          </div>
        )}
      </Modal>
    </>
  )
}
