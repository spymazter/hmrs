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
  const canViewReckoner = has('leave.quota.manage', 'leave.final_approve') || user?.is_admin
  const canManageContractPolicies = canViewReckoner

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
  const [reckoner, setReckoner] = useState(null)
  const [reckonerBusy, setReckonerBusy] = useState(false)
  const [reckonerPage, setReckonerPage] = useState(1)
  const [form, setForm] = useState({ employee_id: user?.employee_id || '', leave_type_id: '', from_date: todayStr(), to_date: todayStr(), reason: '', is_full_day: true, restricted_holiday_id: '' })
  const [quotaForm, setQuotaForm] = useState({ employee_id: '', leave_type_id: '', days: '' })
  const [contractPolicies, setContractPolicies] = useState([])
  const [policyModal, setPolicyModal] = useState(null)
  const [rhForm, setRhForm] = useState({ holiday_date: '', name: '', reason: '' })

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
    if (canManageContractPolicies) {
      api.get('/leaves/contract-policies').then((r) => setContractPolicies(r.data)).catch(() => {})
    }
    if (has('employee.view')) api.get('/employees?limit=500').then((r) => setEmployees(r.data.items)).catch(() => {})
  }

  useEffect(() => { load() }, [year, user?.id])

  useEffect(() => { setReckonerPage(1) }, [year])

  useEffect(() => {
    if (!canViewReckoner) {
      setReckoner(null)
      return undefined
    }
    let active = true
    setReckonerBusy(true)
    api.get(`/leaves/ready-reckoner?year=${year}`)
      .then((r) => { if (active) setReckoner(r.data) })
      .catch((err) => { if (active) setError(errorMessage(err)) })
      .finally(() => { if (active) setReckonerBusy(false) })
    return () => { active = false }
  }, [year, user?.id, canViewReckoner])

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

  const saveContractPolicy = () => {
    if (!policyModal) return
    const payload = {
      employment_type: policyModal.employment_type || 'Contract',
      contract_end_date: policyModal.contract_end_date || null,
      contract_leave_days: policyModal.contract_leave_days === '' || policyModal.contract_leave_days == null
        ? null
        : Number(policyModal.contract_leave_days),
      biometric_exempt: Boolean(policyModal.biometric_exempt),
      biometric_exempt_note: policyModal.biometric_exempt_note || '',
    }
    report(api.put(`/leaves/contract-policies/${policyModal.id}`, payload).then(() => setPolicyModal(null)), 'Consultant leave policy updated')
  }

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

  const downloadTemplate = async (path, name) => {
    try {
      const response = await api.get(path, { responseType: 'blob' })
      const url = URL.createObjectURL(new Blob([response.data]))
      const link = document.createElement('a')
      link.href = url; link.download = name; link.click()
      URL.revokeObjectURL(url)
    } catch (err) { setError(errorMessage(err)) }
  }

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
  const RECKONER_PAGE_SIZE = 25
  const allReckonerRows = reckoner?.summary || []
  const reckonerTotalPages = Math.max(1, Math.ceil(allReckonerRows.length / RECKONER_PAGE_SIZE))
  const reckonerSafePage = Math.min(Math.max(1, reckonerPage), reckonerTotalPages)
  const reckonerRows = allReckonerRows.slice(
    (reckonerSafePage - 1) * RECKONER_PAGE_SIZE,
    reckonerSafePage * RECKONER_PAGE_SIZE,
  )

  return (
    <>
      <PageHead title="Leave management" subtitle="Applications, department manager approval, optional HR verification, Super Manager final decision and yearly quotas"
        actions={<button className="btn btn-primary" onClick={() => setModal(true)}><Plus size={15} /> Apply leave</button>} />
      <Notice type="error">{error}</Notice><Notice type="success">{notice}</Notice>

      <div style={{ marginBottom: 16 }}>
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
                { label: 'Quota', render: (r) => r.unlimited ? 'Unlimited' : r.quota },
                { label: 'Used', render: (r) => r.used },
                { label: 'Pending', render: (r) => r.pending },
                { label: 'Balance', render: (r) => <span className="strong">{r.unlimited ? 'Unlimited' : r.remaining}</span> },
                { label: 'Source', render: (r) => <Badge status={r.unlimited ? 'pending' : r.source === 'employee' ? 'approved' : 'info'}>{r.unlimited ? 'unlimited' : r.source}</Badge> },
              ]} />
              <div className="muted" style={{ fontSize: 12, marginTop: 12, lineHeight: 1.7 }}>
                Completed 1 year: <span className="strong">CL 12 · EL 18 · RH 2</span>. LOP is unlimited and can be taken after other paid leave balances are exhausted.
                <br />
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
      </div>

      {canViewReckoner && (
        <Card
          title="HR Ready Reckoner — leave summary"
          subtitle={`All employees and consultants · CL / EL / RH entitlements, approved leave taken and balances for ${year}`}
          style={{ marginBottom: 16 }}
          actions={<div className="row-actions">
            <button className="btn btn-outline btn-sm" onClick={() => {
              setReckonerBusy(true)
              api.get(`/leaves/ready-reckoner?year=${year}`)
                .then((r) => setReckoner(r.data))
                .catch((err) => setError(errorMessage(err)))
                .finally(() => setReckonerBusy(false))
            }} disabled={reckonerBusy}><RefreshCw size={14} /> Refresh</button>
            <button className="btn btn-primary btn-sm" onClick={() => downloadTemplate(
              `/leaves/ready-reckoner?year=${year}&format=xlsx`,
              `VIIO_HR_Ready_Reckoner_Leave_Summary_${year}.xlsx`,
            )}><Download size={14} /> Download Excel</button>
          </div>}
        >
          {reckonerBusy && !reckoner ? <div className="loader">Building Ready Reckoner…</div> : (
            <>
              <DataTable
                rows={reckonerRows}
                emptyText="No employees found for this year"
                columns={[
                { label: 'Staff ID', render: (r) => <span className="strong">{r.staff_id}</span> },
                { label: 'Full Name', render: (r) => r.full_name },
                { label: 'Category', render: (r) => <Badge status={r.category === 'Consultant' ? 'info' : 'active'}>{r.category}</Badge> },
                { label: 'Department', render: (r) => r.department || '—' },
                { label: 'CL Entitled', render: (r) => r.cl_entitled },
                { label: 'CL Taken', render: (r) => r.cl_taken },
                { label: 'CL Balance', render: (r) => <span className="strong">{r.cl_balance}</span> },
                { label: 'EL Entitled', render: (r) => r.el_entitled },
                { label: 'EL Taken', render: (r) => r.el_taken },
                { label: 'EL Balance', render: (r) => <span className="strong">{r.el_balance}</span> },
                { label: 'RH Entitled', render: (r) => r.rh_entitled },
                { label: 'RH Taken', render: (r) => r.rh_taken },
                { label: 'RH Balance', render: (r) => <span className="strong">{r.rh_balance}</span> },
                { label: 'Overall Status', render: (r) => <Badge status={r.overall_status === 'Active' ? 'approved' : 'inactive'}>{r.overall_status}</Badge> },
                ]}
              />
              <div className="toolbar" style={{ justifyContent: 'space-between', marginTop: 12, marginBottom: 0 }}>
                <span className="muted" style={{ fontSize: 12 }}>
                  Showing {allReckonerRows.length ? ((reckonerSafePage - 1) * RECKONER_PAGE_SIZE) + 1 : 0}–{Math.min(reckonerSafePage * RECKONER_PAGE_SIZE, allReckonerRows.length)} of {allReckonerRows.length} employees
                </span>
                <div className="row-actions">
                  <button className="btn btn-outline btn-sm" disabled={reckonerSafePage <= 1} onClick={() => setReckonerPage((page) => Math.max(1, page - 1))}>Previous</button>
                  <span className="muted" style={{ fontSize: 12 }}>Page {reckonerSafePage} of {reckonerTotalPages}</span>
                  <button className="btn btn-outline btn-sm" disabled={reckonerSafePage >= reckonerTotalPages} onClick={() => setReckonerPage((page) => Math.min(reckonerTotalPages, page + 1))}>Next</button>
                </div>
              </div>
            </>
          )}
          <div className="muted" style={{ fontSize: 11.5, marginTop: 12, lineHeight: 1.6 }}>
            Excel export includes <strong>Employee Master</strong>, <strong>Leave Register</strong> and <strong>Leave Summary</strong> sheets.
            Balance shown here = entitlement − approved leave taken. Pending requests are not deducted in this report.
          </div>
        </Card>
      )}

      {canManageContractPolicies && (
        <Card
          title="Consultant & contract leave management"
          subtitle="Manage annual contract leave (EL), contract dates and biometric punch exceptions. Contract leave does not carry over."
          style={{ marginBottom: 16 }}
          actions={<button className="btn btn-outline btn-sm" onClick={() => {
            api.get('/leaves/contract-policies').then((r) => setContractPolicies(r.data)).catch((err) => setError(errorMessage(err)))
          }}><RefreshCw size={14} /> Refresh</button>}
        >
          <DataTable rows={contractPolicies} emptyText="No contract employees or consultants found" columns={[
            { label: 'Employee', render: (r) => <><span className="strong">{r.full_name}</span><span className="sub">{r.employee_code}</span></> },
            { label: 'Category', render: (r) => <Badge status={r.staff_category === 'Consultant' ? 'info' : 'active'}>{r.staff_category}</Badge> },
            { label: 'Employment', render: (r) => <><Badge status={r.employment_type === 'Contract' ? 'approved' : 'inactive'}>{r.employment_type}</Badge>{r.contract_end_date && <span className="sub">Ends {r.contract_end_date}</span>}</> },
            { label: 'Annual leave days', render: (r) => <span className="strong">{r.employment_type === 'Contract' && r.contract_leave_days != null ? `${r.contract_leave_days} days` : '—'}</span> },
            { label: 'Biometric exception', render: (r) => r.biometric_exempt ? <><Badge status="pending">Exempt</Badge>{r.biometric_exempt_note && <span className="sub">{r.biometric_exempt_note}</span>}</> : '—' },
            { label: 'Actions', className: 'text-right', render: (r) => <button className="btn btn-outline btn-sm" onClick={() => setPolicyModal({ ...r, contract_end_date: r.contract_end_date || '', contract_leave_days: r.contract_leave_days ?? '', biometric_exempt_note: r.biometric_exempt_note || '' })}>Edit policy</button> },
          ]} />
          <div className="muted" style={{ fontSize: 11.5, marginTop: 12, lineHeight: 1.6 }}>
            Contract staff receive their annual entitlement in <strong>Earned Leave (EL)</strong>; CL and RH are disabled for them and balances reset every calendar year.
            Biometric-exempt employees are excluded from the biometric attendance headcount and can be noted with a reason.
          </div>
        </Card>
      )}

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
            {r.hr_verified_at ? 'HR ✓ ' : 'HR (optional) · '}
            {(r.final_decided_at || r.final_approved_at) ? 'Super Manager ✓' : 'Super Manager ·'}
          </div> },
          { label: 'Actions', className: 'text-right', render: (r) => {
            const finalLocked = Boolean(r.final_decided_at || r.final_approved_at || r.status === 'approved')
            return <div className="row-actions" style={{ justifyContent: 'flex-end' }}>
              {!finalLocked && r.status === 'pending' && isManager && <button className="btn btn-success btn-sm" onClick={() => act(r, 'manager-approve')}>Manager approve</button>}
              {!finalLocked && ['pending', 'manager_approved'].includes(r.status) && isHR && !r.hr_verified_at && <button className="btn btn-outline btn-sm" onClick={() => act(r, 'verify')}><ShieldCheck size={13} /> Verify (optional)</button>}
              {!finalLocked && isFinal && <button className="btn btn-success btn-sm" onClick={() => act(r, 'final-approve')}>{r.status === 'rejected' ? 'Override & approve' : 'Final approve'}</button>}
              {!finalLocked && isFinal && <button className="btn btn-danger btn-sm" title="Final reject" onClick={() => act(r, 'reject')}><X size={14} /> Final reject</button>}
              {!finalLocked && !isFinal && ['pending', 'manager_approved', 'verified'].includes(r.status) && (isManager || isHR) && <button className="btn btn-danger btn-sm btn-icon" title="Reject" onClick={() => act(r, 'reject')}><X size={14} /></button>}
              {finalLocked ? '—' : null}
            </div>
          } },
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

      <Modal
        open={!!policyModal}
        onClose={() => setPolicyModal(null)}
        title={policyModal ? `Edit consultant leave policy — ${policyModal.full_name}` : 'Edit consultant leave policy'}
        footer={<><button className="btn btn-outline" onClick={() => setPolicyModal(null)}>Cancel</button><button className="btn btn-primary" onClick={saveContractPolicy}>Save policy</button></>}
      >
        {policyModal && (
          <div className="form-grid">
            <Field label="Employee" full><strong>{policyModal.full_name} · {policyModal.employee_code}</strong></Field>
            <Field label="Employment type">
              <SearchableSelect
                value={policyModal.employment_type}
                onChange={(v) => setPolicyModal({ ...policyModal, employment_type: v })}
                options={[{ value: 'Contract', label: 'Contract' }, { value: 'Permanent', label: 'Permanent' }]}
                clearable={false}
              />
            </Field>
            <Field label="Annual leave days" hint="Stored as Earned Leave (EL) for contract staff; no carry-over">
              <input type="number" min="0" max="365" value={policyModal.contract_leave_days ?? ''} onChange={(e) => setPolicyModal({ ...policyModal, contract_leave_days: e.target.value })} />
            </Field>
            <Field label="Contract end date" hint="Optional here; used for renewal notifications">
              <input type="date" value={policyModal.contract_end_date || ''} onChange={(e) => setPolicyModal({ ...policyModal, contract_end_date: e.target.value })} />
            </Field>
            <Field label="Biometric attendance">
              <label className="field-inline" style={{ cursor: 'pointer', paddingTop: 8 }}>
                <input type="checkbox" checked={Boolean(policyModal.biometric_exempt)} onChange={(e) => setPolicyModal({ ...policyModal, biometric_exempt: e.target.checked })} />
                Exempt — does not punch biometric device
              </label>
            </Field>
            {policyModal.biometric_exempt && (
              <Field label="Exception note" full>
                <input value={policyModal.biometric_exempt_note || ''} onChange={(e) => setPolicyModal({ ...policyModal, biometric_exempt_note: e.target.value })} placeholder="Reason or note" />
              </Field>
            )}
          </div>
        )}
      </Modal>
    </>
  )
}
