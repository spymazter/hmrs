import { useEffect, useState } from 'react'
import { Check, ChevronDown, Download, Plus, RefreshCw, ShieldCheck, Upload, X } from 'lucide-react'
import api, { errorMessage } from '../api'
import { useAuth } from '../context/AuthContext'
import { Badge, Card, DataTable, Field, Modal, Notice, PageHead, SearchableSelect, todayStr } from '../components/ui'

const currentYear = new Date().getFullYear()

function formatDateTime(value) {
  if (!value) return '—'
  return new Date(value).toLocaleString(undefined, {
    day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit',
  })
}

export default function Leaves() {
  const { user, has } = useAuth()
  const isHR = has('leave.verify') || has('leave.quota.manage') || user?.is_admin
  const isManager = has('leave.manager_approve') || user?.is_admin
  const isFinal = has('leave.final_approve') || user?.is_admin

  const [rows, setRows] = useState([])
  const [types, setTypes] = useState([])
  const [employees, setEmployees] = useState([])
  const [balances, setBalances] = useState([])
  const [balanceEmployeeId, setBalanceEmployeeId] = useState(user?.employee_id || '')
  const [balanceRequests, setBalanceRequests] = useState([])
  const [balanceBusy, setBalanceBusy] = useState(false)
  const [balanceRefresh, setBalanceRefresh] = useState(0)
  const [quotas, setQuotas] = useState([])
  const [holidayList, setHolidayList] = useState([])
  const [compOffs, setCompOffs] = useState([])
  const [year, setYear] = useState(currentYear)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [modal, setModal] = useState(false)
  const [quotaFile, setQuotaFile] = useState(null)
  const [holidayFile, setHolidayFile] = useState(null)
  const [rhListFile, setRhListFile] = useState(null)
  const [ghListFile, setGhListFile] = useState(null)
  const [refreshingReports, setRefreshingReports] = useState(false)
  const [holidayListsOpen, setHolidayListsOpen] = useState(false)
  const [form, setForm] = useState({ employee_id: user?.employee_id || '', leave_type_id: '', from_date: todayStr(), to_date: todayStr(), reason: '', is_full_day: true, restricted_holiday_id: '' })
  const [quotaForm, setQuotaForm] = useState({ employee_id: '', leave_type_id: '', days: '' })
  const [rhForm, setRhForm] = useState({ holiday_date: '', name: '', reason: '' })
  const [accrual, setAccrual] = useState({ start_date: `${currentYear}-01-01`, end_date: todayStr() })

  const load = () => {
    api.get('/leaves/requests').then((r) => setRows(r.data)).catch((e) => setError(errorMessage(e)))
    api.get('/leave-types').then((r) => {
      setTypes(r.data)
      setForm((f) => ({ ...f, leave_type_id: f.leave_type_id || r.data[0]?.id || '' }))
    }).catch(() => {})
    if (isHR) {
      api.get(`/leaves/quotas?year=${year}`).then((r) => setQuotas(r.data)).catch(() => {})
    }
    api.get(`/leaves/holiday-list?year=${year}`).then((r) => setHolidayList(r.data)).catch(() => {})
    api.get('/leaves/comp-offs').then((r) => setCompOffs(r.data)).catch(() => {})
    if (has('employee.view')) api.get('/employees?limit=500').then((r) => setEmployees(r.data.items)).catch(() => {})
  }

  useEffect(() => { load() }, [year, user?.id])

  useEffect(() => {
    const employeeId = Number(balanceEmployeeId || user?.employee_id || 0)
    if (!employeeId) {
      setBalances([])
      setBalanceRequests([])
      return undefined
    }
    let active = true
    setBalanceBusy(true)
    Promise.all([
      api.get(`/leaves/balances?year=${year}&employee_id=${employeeId}`),
      api.get(`/leaves/requests?employee_id=${employeeId}`),
    ]).then(([balanceResponse, requestResponse]) => {
      if (!active) return
      setBalances(balanceResponse.data)
      setBalanceRequests(requestResponse.data)
    }).catch((err) => {
      if (!active) return
      setBalances([])
      setBalanceRequests([])
      setError(errorMessage(err))
    }).finally(() => {
      if (active) setBalanceBusy(false)
    })
    return () => { active = false }
  }, [year, balanceEmployeeId, user?.employee_id, user?.id, balanceRefresh])

  const report = async (promise, success) => {
    setError(''); setNotice('')
    try {
      const result = await promise
      setNotice(typeof success === 'function' ? success(result) : success)
      load()
      setBalanceRefresh((value) => value + 1)
    } catch (err) { setError(errorMessage(err)) }
  }

  const act = (row, action) => {
    let body = {}
    if (action === 'reject') {
      const reason = window.prompt('Reason for rejection', '')
      if (!reason) return
      body = { reason }
    }
    report(api.post(`/leaves/requests/${row.id}/${action}`, body), `Leave ${action === 'reject' ? 'rejected' : action.replace('-', ' ')}d`)
  }

  const apply = () => {
    const selectedType = types.find((t) => t.id === Number(form.leave_type_id))
    const payload = {
      ...form,
      employee_id: Number(form.employee_id || user.employee_id),
      leave_type_id: Number(form.leave_type_id),
      restricted_holiday_id: selectedType?.code === 'RH' ? Number(form.restricted_holiday_id) || null : null,
    }
    report(api.post('/leaves/requests', payload).then(() => setModal(false)), 'Leave application submitted')
  }

  const saveQuota = () => report(
    api.post('/leaves/quotas', {
      employee_id: Number(quotaForm.employee_id) || null,
      leave_type_id: Number(quotaForm.leave_type_id),
      year: Number(year),
      days: Number(quotaForm.days),
    }),
    'Yearly quota saved',
  )

  const uploadQuota = () => {
    if (!quotaFile) { setError('Choose a quota file first'); return }
    const body = new FormData()
    body.append('file', quotaFile)
    report(api.post('/leaves/quotas/upload', body), 'Leave quotas uploaded')
  }

  const saveHoliday = () => report(
    api.post('/leaves/restricted-holidays', { ...rhForm, year: Number(year) }),
    'Restricted holiday added',
  )

  const refreshReports = (targetYear) => {
    setRefreshingReports(true)
    return api.post(`/leaves/holiday-list/recompute?year=${targetYear}`).then((r) => r.data)
      .finally(() => setRefreshingReports(false))
  }

  const uploadDedicatedList = (kind, file, label) => {
    if (!file) { setError(`Choose a ${label} file first`); return }
    const body = new FormData()
    body.append('year', String(year))
    body.append('kind', kind)
    body.append('file', file)
    report(
      api.post('/leaves/holiday-list/upload', body).then((r) => r.data).then(async (result) => {
        try {
          return { ...result, refreshed: await refreshReports(result.year) }
        } catch (err) {
          return { ...result, refreshError: errorMessage(err) }
        }
      }),
      (result) => {
        const count = kind === 'RH'
          ? `${result.rh_created} added, ${result.rh_updated} updated`
          : `${result.holiday_created} added, ${result.holiday_updated} updated`
        const base = `${label} uploaded for ${result.year}: ${count}${result.skipped.length ? ` · ${result.skipped.length} row(s) skipped` : ''}`
        if (result.refreshError) return `${base} · reports refresh failed: ${result.refreshError}`
        return `${base} · ${result.refreshed?.applied ?? 0} report row(s) refreshed`
      },
    )
  }

  const uploadHoliday = () => {
    if (!holidayFile) { setError('Choose a yearly holiday list file first'); return }
    const body = new FormData()
    body.append('year', String(year))
    body.append('file', holidayFile)
    report(
      api.post('/leaves/holiday-list/upload', body).then((r) => r.data).then(async (result) => {
        try {
          return { ...result, refreshed: await refreshReports(result.year) }
        } catch (err) {
          return { ...result, refreshError: errorMessage(err) }
        }
      }),
      (result) => {
        const details = `${result.rh_created} RH added, ${result.rh_updated} RH updated, `
          + `${result.holiday_created} compulsory holidays added, ${result.holiday_updated} updated`
        const base = `Holiday list uploaded for ${result.year}: ${details}${result.skipped.length ? ` · ${result.skipped.length} row(s) skipped` : ''}`
        if (result.refreshError) return `${base} · reports refresh failed: ${result.refreshError}`
        return `${base} · ${result.refreshed?.applied ?? 0} report row(s) refreshed`
      },
    )
  }

  const accrue = () => report(
    api.post('/attendance/advanced/comp-offs/accrue', accrual),
    'Comp off accrual completed',
  )

  const downloadTemplate = async (path, name) => {
    try {
      const response = await api.get(path, { responseType: 'blob' })
      const url = URL.createObjectURL(new Blob([response.data]))
      const link = document.createElement('a')
      link.href = url; link.download = name; link.click()
      URL.revokeObjectURL(url)
    } catch (err) { setError(errorMessage(err)) }
  }

  const compBalance = compOffs[0]?.balance
  const employeeOptions = employees.map((e) => ({ value: e.id, label: `${e.employee_code} — ${e.full_name || `${e.first_name} ${e.last_name}`}` }))
  const typeOptions = types.map((t) => ({ value: t.id, label: `${t.code ? `${t.code} — ` : ''}${t.name}` }))
  const holidayOptions = holidayList
    .filter((h) => h.type === 'RH')
    .map((h) => ({ value: h.id.replace('RH-', ''), label: `${h.holiday_date} — ${h.name}` }))
  const canBrowseBalances = has('employee.view') && (isHR || isFinal)
  const selectedBalanceEmployee = employees.find((e) => e.id === Number(balanceEmployeeId)) || null
  const balanceEmployeeLabel = selectedBalanceEmployee
    ? `${selectedBalanceEmployee.employee_code} — ${selectedBalanceEmployee.full_name || `${selectedBalanceEmployee.first_name} ${selectedBalanceEmployee.last_name}`.trim()}`
    : balances[0] ? `${balances[0].employee_code} — ${balances[0].employee_name}` : ''
  const lastApplication = balanceRequests.reduce((latest, request) => {
    if (!latest) return request
    const latestTime = new Date(latest.created_at || 0).getTime()
    const requestTime = new Date(request.created_at || 0).getTime()
    return requestTime > latestTime ? request : latest
  }, null)

  return (
    <>
      <PageHead title="Leave management" subtitle="Applications, manager approval, HR verification, admin final approval and yearly quotas"
        actions={<button className="btn btn-primary" onClick={() => setModal(true)}><Plus size={15} /> Apply leave</button>} />
      <Notice type="error">{error}</Notice><Notice type="success">{notice}</Notice>

      <div className="grid grid-2" style={{ marginBottom: 16 }}>
        <Card
          title={canBrowseBalances ? 'Employee leave balances' : 'My leave balances'}
          subtitle={canBrowseBalances
            ? 'Search by employee code or name to view balances and the latest application'
            : 'Verified against HR yearly quotas'}
          actions={
            <div className="field-inline"><label>Year</label><input type="number" value={year} onChange={(e) => setYear(Number(e.target.value))} style={{ width: 100 }} /></div>
          }
        >
          {canBrowseBalances && (
            <Field label="Employee" hint={balanceEmployeeLabel ? `Showing ${balanceEmployeeLabel}` : 'Search by code or name'}>
              <SearchableSelect
                value={balanceEmployeeId}
                onChange={setBalanceEmployeeId}
                options={employeeOptions}
                placeholder="Search employee code or name"
              />
            </Field>
          )}
          {canBrowseBalances && !balanceEmployeeId ? (
            <div className="muted" style={{ padding: '20px 0', textAlign: 'center' }}>
              Select an employee to see their leave balances and last application.
            </div>
          ) : balanceBusy ? (
            <div className="loader">Loading leave balances…</div>
          ) : (
            <>
              <DataTable rows={balances} emptyText="No balance data available" columns={[
                { label: 'Leave', render: (r) => <span className="strong">{r.leave_type_code || r.leave_type_name}</span> },
                { label: 'Quota', render: (r) => r.quota },
                { label: 'Used', render: (r) => r.used },
                { label: 'Pending', render: (r) => r.pending },
                { label: 'Balance', render: (r) => <span className="strong">{r.remaining}</span> },
                { label: 'Source', render: (r) => <Badge status={r.source === 'employee' ? 'approved' : 'info'}>{r.source}</Badge> },
              ]} />
              <div className="muted" style={{ fontSize: 12, marginTop: 12, lineHeight: 1.7 }}>
                {lastApplication ? (
                  <>
                    <span className="strong">Last applied:</span>{' '}
                    {formatDateTime(lastApplication.created_at)} ·{' '}
                    {lastApplication.leave_type_code || lastApplication.leave_type_name || 'Leave'} ·{' '}
                    {lastApplication.from_date} → {lastApplication.to_date}{' '}
                    <Badge status={lastApplication.status} />
                  </>
                ) : 'No leave applications from this employee yet.'}
              </div>
            </>
          )}
        </Card>
        <Card title="Compensatory off" subtitle="1 day for every 9 extra hours worked"
          actions={<Badge status="info">{compBalance ? `${compBalance.earned_days} days earned` : 'No auto accrual yet'}</Badge>}>
          <div className="form-grid" style={{ marginBottom: 12 }}>
            <Field label="From"><input type="date" value={accrual.start_date} onChange={(e) => setAccrual({ ...accrual, start_date: e.target.value })} /></Field>
            <Field label="To"><input type="date" value={accrual.end_date} onChange={(e) => setAccrual({ ...accrual, end_date: e.target.value })} /></Field>
            <div style={{ gridColumn: '1 / -1' }}>
              <button className="btn btn-primary" disabled={!isHR} onClick={accrue}><ShieldCheck size={15} /> Accrue from attendance</button>
            </div>
          </div>
          <DataTable rows={compOffs.slice(0, 8)} emptyText="No auto-accrued comp off yet" columns={[
            { label: 'Employee', render: (r) => r.employee_id },
            { label: 'Work date', render: (r) => r.work_date },
            { label: 'Days', render: (r) => <span className="strong">{r.days}</span> },
            { label: 'Source', render: (r) => <Badge status="info">{r.source}</Badge> },
          ]} />
        </Card>
      </div>

      {isHR && (
        <>
          <Card title="HR yearly leave mapping" subtitle="CL 12 · EL 18 · RH 2. Apply to all employees or map one employee.">
            <div className="form-grid">
              <Field label="Employee (blank = global)"><SearchableSelect value={quotaForm.employee_id} onChange={(v) => setQuotaForm({ ...quotaForm, employee_id: v })} options={employeeOptions} placeholder="All employees" /></Field>
              <Field label="Leave type"><SearchableSelect value={quotaForm.leave_type_id} onChange={(v) => setQuotaForm({ ...quotaForm, leave_type_id: v })} options={typeOptions} placeholder="Select leave type" clearable={false} /></Field>
              <Field label="Days"><input type="number" min="0" value={quotaForm.days} onChange={(e) => setQuotaForm({ ...quotaForm, days: e.target.value })} /></Field>
              <div style={{ display: 'flex', alignItems: 'end' }}><button className="btn btn-primary" onClick={saveQuota}>Save quota</button></div>
              <Field label="Upload quotas (CSV/XLSX)" full>
                <div className="toolbar"><input type="file" accept=".csv,.xlsx,.xlsm" onChange={(e) => setQuotaFile(e.target.files?.[0] || null)} />
                  <button className="btn btn-outline" onClick={uploadQuota}><Upload size={14} /> Upload</button>
                  <button className="btn btn-outline" onClick={() => downloadTemplate(`/leaves/quotas/template?file_format=csv`, 'leave_quotas_template.csv')}><Download size={14} /> Template</button>
                </div>
              </Field>
            </div>
            <DataTable rows={quotas.slice(0, 20)} emptyText="No yearly quota mappings yet" columns={[
              { label: 'Scope', render: (r) => <Badge status={r.scope === 'employee' ? 'approved' : 'info'}>{r.scope}</Badge> },
              { label: 'Employee', render: (r) => r.employee_code || 'All employees' },
              { label: 'Leave', render: (r) => r.leave_type_code || r.leave_type_name },
              { label: 'Year', render: (r) => r.year },
              { label: 'Days', render: (r) => <span className="strong">{r.days}</span> },
            ]} />
          </Card>

          <Card
            title="Yearly holiday lists"
            subtitle={`Upload the ${year} lists once a year; RH (restricted) is optional, GH (gazetted) is compulsory.`}
            actions={
              <button className="btn btn-outline btn-sm" onClick={() => setHolidayListsOpen((open) => !open)}>
                <ChevronDown size={14} style={{ transform: holidayListsOpen ? 'rotate(180deg)' : 'none' }} />
                {holidayListsOpen ? 'Hide lists' : 'Show lists'}
              </button>
            }
          >
            {holidayListsOpen && (
              <>
                <div className="form-grid">
              <Field label="List year"><input type="number" min="2000" max="2100" value={year} onChange={(e) => setYear(Number(e.target.value) || currentYear)} /></Field>
              <Field label="RH date"><input type="date" value={rhForm.holiday_date} onChange={(e) => setRhForm({ ...rhForm, holiday_date: e.target.value })} /></Field>
              <Field label="RH name"><input value={rhForm.name} onChange={(e) => setRhForm({ ...rhForm, name: e.target.value })} placeholder="e.g. Diwali RH" /></Field>
              <Field label="Reason" full><input value={rhForm.reason} onChange={(e) => setRhForm({ ...rhForm, reason: e.target.value })} /></Field>
              <div style={{ display: 'flex', alignItems: 'end' }}><button className="btn btn-primary" onClick={saveHoliday}>Add RH</button></div>
              <Field label="Upload restricted holidays (RH)" full>
                <div className="toolbar">
                  <input type="file" accept=".csv,.xlsx,.xlsm" onChange={(e) => setRhListFile(e.target.files?.[0] || null)} />
                  <button className="btn btn-outline" onClick={() => uploadDedicatedList('RH', rhListFile, 'RH list')}><Upload size={14} /> Upload RH list</button>
                  <button className="btn btn-outline" onClick={() => downloadTemplate(`/leaves/holiday-list/template?file_format=csv&year=${year}&kind=RH`, 'restricted_holidays_template.csv')}><Download size={14} /> RH CSV template</button>
                  <button className="btn btn-outline" onClick={() => downloadTemplate(`/leaves/holiday-list/template?file_format=xlsx&year=${year}&kind=RH`, 'restricted_holidays_template.xlsx')}><Download size={14} /> RH XLSX template</button>
                </div>
                <p className="muted" style={{ fontSize: 12, marginTop: 8 }}>
                  Columns: <strong>Date, Name, Year, Reason</strong>. Dates outside {year} are skipped; existing dates are updated, never deleted.
                </p>
              </Field>
              <Field label="Upload gazetted holidays (GH)" full>
                <div className="toolbar">
                  <input type="file" accept=".csv,.xlsx,.xlsm" onChange={(e) => setGhListFile(e.target.files?.[0] || null)} />
                  <button className="btn btn-outline" onClick={() => uploadDedicatedList('GH', ghListFile, 'GH list')}><Upload size={14} /> Upload GH list</button>
                  <button className="btn btn-outline" onClick={() => downloadTemplate(`/leaves/holiday-list/template?file_format=csv&year=${year}&kind=GH`, 'gazetted_holidays_template.csv')}><Download size={14} /> GH CSV template</button>
                  <button className="btn btn-outline" onClick={() => downloadTemplate(`/leaves/holiday-list/template?file_format=xlsx&year=${year}&kind=GH`, 'gazetted_holidays_template.xlsx')}><Download size={14} /> GH XLSX template</button>
                </div>
                <p className="muted" style={{ fontSize: 12, marginTop: 8 }}>
                  Columns: <strong>Date, Name, Year, Reason</strong>. These are compulsory holidays and update attendance/report rows automatically.
                </p>
              </Field>
              <Field label="Upload combined list (RH + GH)" full>
                <div className="toolbar">
                  <input type="file" accept=".csv,.xlsx,.xlsm" onChange={(e) => setHolidayFile(e.target.files?.[0] || null)} />
                  <button className="btn btn-outline" onClick={uploadHoliday}><Upload size={14} /> Upload for {year}</button>
                  <button className="btn btn-outline" disabled={refreshingReports} onClick={() => report(
                    refreshReports(year),
                    (result) => `${result.applied} attendance/report row(s) refreshed for ${year}`,
                  )}><RefreshCw size={14} /> {refreshingReports ? 'Refreshing…' : 'Refresh reports'}</button>
                  <button className="btn btn-outline" onClick={() => downloadTemplate(`/leaves/holiday-list/template?file_format=csv&year=${year}`, 'holiday_list_template.csv')}><Download size={14} /> CSV template</button>
                  <button className="btn btn-outline" onClick={() => downloadTemplate(`/leaves/holiday-list/template?file_format=xlsx&year=${year}`, 'holiday_list_template.xlsx')}><Download size={14} /> XLSX template</button>
                </div>
                <p className="muted" style={{ fontSize: 12, marginTop: 8 }}>
                  Template <strong>Type</strong> column: <strong>RH</strong> = restricted holiday, <strong>GH</strong> = gazetted holiday.
                  Rows for a different year are skipped; existing dates are updated, never deleted.
                  Upload refreshes attendance and report rows on those dates automatically; use <strong>Refresh reports</strong> to repeat it.
                </p>
              </Field>
                </div>
                <DataTable rows={holidayList} emptyText="No holidays uploaded for this year" columns={[
                  { label: 'Type', render: (r) => <Badge status={r.type === 'RH' ? 'pending' : 'holiday'}>{r.type === 'RH' ? 'RH (restricted)' : 'GH (gazetted)'}</Badge> },
                  { label: 'Date', render: (r) => <span className="strong">{r.holiday_date}</span> },
                  { label: 'Name', render: (r) => r.name },
                  { label: 'Year', render: (r) => r.year },
                  { label: 'Reason', render: (r) => r.reason || '—' },
                ]} />
              </>
            )}
          </Card>
        </>
      )}

      <Card title={`Leave requests (${rows.length})`} style={{ marginTop: 16 }}>
        <DataTable rows={rows} emptyText="No leave applications yet" columns={[
          { label: 'Employee', render: (r) => <span className="strong">{r.employee_name}</span> },
          { label: 'Leave', render: (r) => <Badge status="info">{r.leave_type_code || r.leave_type_name}</Badge> },
          { label: 'From', render: (r) => r.from_date },
          { label: 'To', render: (r) => r.to_date },
          { label: 'Reason', render: (r) => r.reason || '—' },
          { label: 'Status', render: (r) => <Badge status={r.status} /> },
          { label: 'Stages', render: (r) => <div className="muted" style={{ fontSize: 11 }}>
            {r.manager_approved_at ? 'Manager ✓ ' : 'Manager · '}
            {r.hr_verified_at ? 'HR ✓ ' : 'HR · '}
            {r.final_approved_at ? 'Admin ✓' : 'Admin ·'}
          </div> },
          { label: 'Actions', className: 'text-right', render: (r) => <div className="row-actions" style={{ justifyContent: 'flex-end' }}>
            {r.status === 'pending' && isManager && <button className="btn btn-success btn-sm" onClick={() => act(r, 'manager-approve')}>Manager approve</button>}
            {(r.status === 'manager_approved' || r.status === 'pending') && isHR && !r.hr_verified_at && <button className="btn btn-outline btn-sm" onClick={() => act(r, 'verify')}><ShieldCheck size={13} /> Verify</button>}
            {r.status === 'verified' && isFinal && <button className="btn btn-success btn-sm" onClick={() => act(r, 'final-approve')}>Final approve</button>}
            {!['approved', 'rejected'].includes(r.status) && (isManager || isHR || isFinal) && <button className="btn btn-danger btn-sm btn-icon" title="Reject" onClick={() => act(r, 'reject')}><X size={14} /></button>}
            {['approved', 'rejected'].includes(r.status) ? '—' : null}
          </div> },
        ]} />
      </Card>

      <Modal open={modal} onClose={() => setModal(false)} title="Apply for leave"
        footer={<><button className="btn btn-outline" onClick={() => setModal(false)}>Cancel</button><button className="btn btn-primary" onClick={apply}>Submit application</button></>}>
        <div className="form-grid">
          {has('employee.view') && <Field label="Employee" full><SearchableSelect value={form.employee_id} onChange={(v) => setForm({ ...form, employee_id: v })} options={employeeOptions} placeholder="Select employee" /></Field>}
          <Field label="Leave type" full><SearchableSelect value={form.leave_type_id} onChange={(v) => setForm({ ...form, leave_type_id: v, restricted_holiday_id: '' })} options={typeOptions} placeholder="Select leave type" clearable={false} /></Field>
          {types.find((t) => t.id === Number(form.leave_type_id))?.code === 'RH' && <Field label="Restricted holiday" full><SearchableSelect value={form.restricted_holiday_id} onChange={(v) => setForm({ ...form, restricted_holiday_id: v })} options={holidayOptions} placeholder="Select from HR list" clearable={false} /></Field>}
          <Field label="From date"><input type="date" value={form.from_date} onChange={(e) => setForm({ ...form, from_date: e.target.value })} /></Field>
          <Field label="To date"><input type="date" value={form.to_date} onChange={(e) => setForm({ ...form, to_date: e.target.value })} /></Field>
          <Field label="Duration"><SearchableSelect value={form.is_full_day} onChange={(v) => setForm({ ...form, is_full_day: v })} options={[{ value: true, label: 'Full day' }, { value: false, label: 'Half day' }]} clearable={false} /></Field>
          <Field label="Reason" full><textarea rows="3" value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} /></Field>
        </div>
      </Modal>
    </>
  )
}
