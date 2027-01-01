import { useEffect, useRef, useState } from 'react'
import { Calculator, CheckCircle2, Download, FileSpreadsheet, Plus, RefreshCw, Trash2, Upload, Wallet } from 'lucide-react'
import api, { errorMessage } from '../api'
import { useAuth } from '../context/AuthContext'
import { Badge, Card, DataTable, Field, Modal, Notice, PageHead, SearchableSelect, Stat } from '../components/ui'

const MONTH_OPTIONS = Array.from({ length: 12 }, (_, i) => ({
  value: i + 1, label: new Date(2020, i, 1).toLocaleString('en', { month: 'long' }),
}))

const EMPTY_STRUCTURE = {
  employee_id: '', effective_from: new Date().toISOString().slice(0, 10), basic: 0, da: 0,
  hra: 0, conveyance: 0, medical_allowance: 0, special_allowance: 0,
  other_earnings: [], provident_fund: 0, esi: 0, professional_tax: 0, income_tax: 0,
  tds_percentage: 0, is_professional_fee: false, professional_charges: 0, other_deductions: [],
}

const emptyAdvance = () => ({
  employee_id: '', title: 'Salary Advance', principal_amount: '', monthly_installment: '',
  opening_recovered: '', start_date: new Date().toISOString().slice(0, 10),
  notes: '', is_active: true,
})

const money = (value) => `₹${Number(value || 0).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`

const professionalTds = (row) => {
  if (!row.is_professional_fee) return 0
  const manual = Number(row.income_tax) || 0
  if (manual) return manual
  const rawPercentage = Number(row.tds_percentage) || 10
  if (rawPercentage > 100) return rawPercentage
  return (Number(row.professional_charges) || 0) * rawPercentage / 100
}

const structureGross = (row) => {
  if (row.is_professional_fee) return (Number(row.professional_charges) || 0) + professionalTds(row) + (Number(row.professional_tax) || 0)
  return (
    (row.basic || 0) + (row.da || 0) + (row.hra || 0) + (row.conveyance || 0)
    + (row.medical_allowance || 0) + (row.special_allowance || 0)
    + (row.other_earnings || []).reduce((sum, item) => sum + (Number(item?.amount) || 0), 0)
  )
}

export default function Payroll() {
  const { has } = useAuth()
  const selfService = has('payslip.view') && !has('payroll.view')
  const [tab, setTab] = useState(selfService ? 'slips' : 'periods')
  const [periods, setPeriods] = useState([])
  const [structures, setStructures] = useState([])
  const [advances, setAdvances] = useState([])
  const [payslips, setPayslips] = useState([])
  const [employees, setEmployees] = useState([])
  const [selectedPeriod, setSelectedPeriod] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [skipMissingStructures, setSkipMissingStructures] = useState(false)
  const [periodModal, setPeriodModal] = useState(false)
  const [newPeriod, setNewPeriod] = useState({ month: new Date().getMonth() + 1, year: new Date().getFullYear() })
  const [structureModal, setStructureModal] = useState(false)
  const [structure, setStructure] = useState(EMPTY_STRUCTURE)
  const [editingStructure, setEditingStructure] = useState(null)
  const [importing, setImporting] = useState(false)
  const [replaceExisting, setReplaceExisting] = useState(false)
  const [advanceModal, setAdvanceModal] = useState(false)
  const [advanceForm, setAdvanceForm] = useState(emptyAdvance())
  const [editingAdvance, setEditingAdvance] = useState(null)
  const [advancePayrollRecovered, setAdvancePayrollRecovered] = useState(0)
  const [advanceError, setAdvanceError] = useState('')
  const fileRef = useRef(null)
  const [downloadModal, setDownloadModal] = useState(false)
  const [downloadPeriods, setDownloadPeriods] = useState([])
  const [includeDemo, setIncludeDemo] = useState(false)
  const [downloading, setDownloading] = useState(false)

  const load = () => {
    api.get('/payroll/periods').then((r) => setPeriods(r.data)).catch((e) => setError(errorMessage(e)))
    if (!selfService) {
      api.get('/payroll/structures').then((r) => setStructures(r.data)).catch(() => {})
      api.get('/payroll/advances').then((r) => setAdvances(r.data)).catch(() => {})
      api.get('/payroll/employees').then((r) => setEmployees(r.data.items)).catch(() => {})
    }
    api.get(`/payroll/payslips${selectedPeriod ? `?period_id=${selectedPeriod}` : ''}`).then((r) => setPayslips(r.data)).catch(() => {})
  }
  useEffect(() => { load() }, [selectedPeriod, selfService])
  useEffect(() => { if (selfService) setTab('slips') }, [selfService])

  const createPeriod = async () => {
    try {
      await api.post('/payroll/periods/from-month', null, { params: newPeriod })
      setPeriodModal(false); setNotice('Payroll period created'); load()
    } catch (err) { setError(errorMessage(err)) }
  }

  const process = async (period) => {
    setBusy(true); setError(''); setNotice('')
    try {
      const r = await api.post('/payroll/process', {
        period_id: period.id, scope: 'device', replace_existing: true,
        skip_missing: skipMissingStructures,
      })
      setNotice(
        `${r.data.processed} live salary slips generated for ${r.data.period}` +
        (r.data.removed_existing ? ` · ${r.data.removed_existing} demo slip(s) removed` : '') +
        (r.data.skipped_missing ? ` · ${r.data.skipped_missing} employee(s) skipped (no salary structure)` : '')
      ); load()
    } catch (err) { setError(errorMessage(err)) } finally { setBusy(false) }
  }

  const markPaid = async (slip) => {
    try { await api.post(`/payroll/payslips/${slip.id}/mark-paid`); setNotice('Marked as paid'); load() }
    catch (err) { setError(errorMessage(err)) }
  }

  const recomputeSlips = async () => {
    const period = periods.find((p) => p.id === selectedPeriod) || periods[0]
    if (!period) { setError('Create a payroll period before recomputing'); return }
    setBusy(true); setError(''); setNotice('')
    try {
      const r = await api.post('/payroll/recompute', { period_id: period.id })
      setNotice(
        `Recomputed ${r.data.processed} live salary slips for ${r.data.period}` +
        (r.data.created ? ` · ${r.data.created} new slip(s) added` : ' · no new slips') +
        (r.data.skipped_missing ? ` · ${r.data.skipped_missing} employee(s) skipped (no salary structure)` : '')
      ); load()
    } catch (err) { setError(errorMessage(err)) } finally { setBusy(false) }
  }

  const download = async (slip) => {
    try {
      const res = await api.get(`/payroll/payslips/${slip.id}/pdf`, { responseType: 'blob' })
      const url = URL.createObjectURL(new Blob([res.data], { type: 'application/pdf' }))
      const link = document.createElement('a')
      link.href = url
      link.download = `payslip_${slip.employee_code}_${slip.period_name}.pdf`
      link.click()
      URL.revokeObjectURL(url)
    } catch (err) { setError(errorMessage(err)) }
  }

  const openStructure = (row) => {
    setEditingStructure(row?.id || null)
    setStructure(row ? { ...EMPTY_STRUCTURE, ...row } : EMPTY_STRUCTURE)
    setStructureModal(true)
  }

  const saveStructure = async () => {
    try {
      const payload = { ...structure }
      if (editingStructure) await api.put(`/payroll/structures/${editingStructure}`, payload)
      else await api.post('/payroll/structures', payload)
      setStructureModal(false); setNotice('Salary structure saved'); load()
    } catch (err) { setError(errorMessage(err)) }
  }

  const openAdvance = (row) => {
    setEditingAdvance(row?.id || null)
    setAdvancePayrollRecovered(row?.payroll_recovered || 0)
    setAdvanceError('')
    setAdvanceForm(row ? {
      employee_id: row.employee_id,
      title: row.title || 'Salary Advance',
      principal_amount: row.principal_amount || '',
      monthly_installment: row.monthly_installment || '',
      opening_recovered: row.opening_recovered || '',
      start_date: row.start_date || '',
      notes: row.notes || '',
      is_active: row.is_active,
    } : emptyAdvance())
    setAdvanceModal(true)
  }

  const saveAdvance = async () => {
    setAdvanceError('')
    const payload = {
      title: (advanceForm.title || '').trim() || 'Salary Advance',
      principal_amount: Number(advanceForm.principal_amount) || 0,
      opening_recovered: Number(advanceForm.opening_recovered) || 0,
      start_date: advanceForm.start_date || null,
      notes: advanceForm.notes || '',
      is_active: !!advanceForm.is_active,
    }
    if (!editingAdvance) payload.employee_id = advanceForm.employee_id
    if (advanceForm.monthly_installment !== '' && advanceForm.monthly_installment !== null && advanceForm.monthly_installment !== undefined) {
      payload.monthly_installment = Number(advanceForm.monthly_installment)
    }
    if (!editingAdvance && !payload.employee_id) { setAdvanceError('Select an employee'); return }
    if (!(payload.principal_amount > 0)) { setAdvanceError('Enter a total advance amount greater than 0'); return }
    if (payload.opening_recovered < 0) { setAdvanceError('Already recovered amount cannot be negative'); return }
    const ledgerRecovered = editingAdvance ? advancePayrollRecovered : 0
    if (payload.opening_recovered + ledgerRecovered > payload.principal_amount) {
      setAdvanceError(`Already recovered cannot exceed the total advance amount (${money(payload.principal_amount)})`); return
    }
    if (payload.monthly_installment !== undefined && !(payload.monthly_installment > 0)) {
      setAdvanceError('Monthly deduction must be greater than 0'); return
    }
    if (editingAdvance && payload.monthly_installment === undefined) payload.monthly_installment = 0
    try {
      if (editingAdvance) await api.put(`/payroll/advances/${editingAdvance}`, payload)
      else await api.post('/payroll/advances', payload)
      setAdvanceModal(false)
      setNotice('Salary advance saved')
      load()
    } catch (err) { setAdvanceError(errorMessage(err)) }
  }

  const removeAdvance = async (row) => {
    const recovered = Number(row.repaid_amount) || 0
    const message = `Delete "${row.title}" for ${row.employee_name}?` +
      (recovered > 0
        ? ` This also removes ${money(recovered)} of recovery records; existing salary slips stay unchanged unless you recompute the period.`
        : '')
    if (!window.confirm(message)) return
    try {
      await api.delete(`/payroll/advances/${row.id}`)
      setNotice('Salary advance deleted')
      load()
    } catch (err) { setError(errorMessage(err)) }
  }

  const downloadSalaryFile = async (url, filename) => {
    try {
      const res = await api.get(url, { responseType: 'blob' })
      const href = URL.createObjectURL(new Blob([res.data]))
      const link = document.createElement('a')
      link.href = href
      link.download = filename
      link.click()
      URL.revokeObjectURL(href)
    } catch (err) { setError(errorMessage(err)) }
  }

  const importStructures = async (event) => {
    const file = event.target.files?.[0]
    if (!file) return
    setImporting(true); setError(''); setNotice('')
    try {
      const body = new FormData()
      body.append('file', file)
      body.append('replace_existing', String(replaceExisting))
      const res = await api.post('/payroll/structures/import', body)
      const result = res.data
      const summary = `${result.created} created, ${result.updated} updated` +
        (result.removed ? `, ${result.removed} existing removed` : '')
      setNotice(`Salary structures imported — ${summary}`)
      if (result.errors?.length) {
        setError(`${result.errors.length} row(s) skipped: ${result.errors.slice(0, 4).join(' | ')}`)
      }
      load()
    } catch (err) { setError(errorMessage(err)) }
    finally {
      setImporting(false)
      event.target.value = ''
    }
  }

  const openDownloadModal = () => {
    setDownloadPeriods(selectedPeriod ? [selectedPeriod] : periods.map((p) => p.id))
    setDownloadModal(true)
  }

  const downloadMultiple = async () => {
    setDownloading(true); setError(''); setNotice('')
    try {
      const res = await api.post('/payroll/payslips/download-zip', {
        period_ids: downloadPeriods,
        include_demo: includeDemo,
      }, { responseType: 'blob' })
      const url = URL.createObjectURL(new Blob([res.data], { type: 'application/zip' }))
      const link = document.createElement('a')
      link.href = url
      link.download = 'salary_slips_multiple_months.zip'
      link.click()
      URL.revokeObjectURL(url)
      setDownloadModal(false)
      setNotice('Salary slips ZIP downloaded')
    } catch (err) { setError(errorMessage(err)) } finally { setDownloading(false) }
  }

  const totalNet = payslips.reduce((sum, p) => sum + (p.net_salary || 0), 0)
  const advancesPrincipalTotal = advances.reduce((sum, a) => sum + (Number(a.principal_amount) || 0), 0)
  const advancesRecoveredTotal = advances.reduce((sum, a) => sum + (Number(a.repaid_amount) || 0), 0)
  const advancesRemainingTotal = advances.reduce((sum, a) => sum + (Number(a.outstanding_amount) || 0), 0)
  const advancePreview = (() => {
    const principal = Number(advanceForm.principal_amount) || 0
    const opening = Number(advanceForm.opening_recovered) || 0
    const ledgerRecovered = editingAdvance ? advancePayrollRecovered : 0
    const recovered = opening + ledgerRecovered
    const remaining = Math.max(0, principal - recovered)
    const rawInstallment = advanceForm.monthly_installment
    const installment = rawInstallment === '' || rawInstallment === null || rawInstallment === undefined
      ? remaining : Number(rawInstallment) || 0
    const installments = installment > 0 && remaining > 0 ? Math.ceil(remaining / installment) : 0
    const last = installments > 0 ? remaining - installment * (installments - 1) : 0
    return { recovered, ledgerRecovered, remaining, installment, installments, last }
  })()

  return (
    <>
      <PageHead
        title={selfService ? 'My salary slips' : 'Payroll'}
        subtitle={selfService ? 'View and download your salary slips' : 'Salary structures, monthly processing and salary slips'}
        actions={selfService ? (
          <button className="btn btn-primary" onClick={openDownloadModal}><Download size={15} /> Download slips</button>
        ) : (
          <button className="btn btn-primary" onClick={() => setPeriodModal(true)}><Plus size={15} /> New period</button>
        )}
      />
      <Notice type="error">{error}</Notice><Notice type="success">{notice}</Notice>
      {!selfService && <Notice type="info">
        Payroll now processes <strong>live biometric employees</strong> (<code>DEV-*</code>) using their device attendance.
        Import salary structures before processing — demo <code>EMP-*</code> slips are removed automatically.
      </Notice>}
      <div className="tabs">
        {!selfService && <button className={`tab ${tab === 'periods' ? 'active' : ''}`} onClick={() => setTab('periods')}>Payroll periods</button>}
        {!selfService && <button className={`tab ${tab === 'structures' ? 'active' : ''}`} onClick={() => setTab('structures')}>Salary structures</button>}
        {!selfService && <button className={`tab ${tab === 'advances' ? 'active' : ''}`} onClick={() => setTab('advances')}>Advances &amp; loans</button>}
        <button className={`tab ${tab === 'slips' ? 'active' : ''}`} onClick={() => setTab('slips')}>{selfService ? 'Salary slips' : 'Salary slips'}</button>
      </div>

      {tab === 'periods' && (
        <Card title="Payroll periods" actions={
          <label className="field-inline" style={{ cursor: 'pointer' }}>
            <input type="checkbox" checked={skipMissingStructures} onChange={(e) => setSkipMissingStructures(e.target.checked)} />
            Process only employees with salary structures
          </label>
        }>
          <DataTable rows={periods} emptyText="No payroll periods yet" columns={[
            { label: 'Period', render: (r) => <><span className="strong">{r.name}</span><span className="sub">{r.start_date} → {r.end_date}</span></> },
            { label: 'Status', render: (r) => <Badge status={r.status} /> },
            { label: 'Slips', render: (r) => <button className="btn btn-outline btn-sm" onClick={() => { setSelectedPeriod(r.id); setTab('slips') }}>View slips</button> },
            { label: 'Actions', className: 'text-right', render: (r) => <div className="row-actions" style={{ justifyContent: 'flex-end' }}>
              <button className="btn btn-primary btn-sm" disabled={busy || r.status === 'paid'} onClick={() => process(r)}><Calculator size={14} /> {r.status === 'draft' ? 'Process' : 'Reprocess'}</button>
            </div> },
          ]} />
        </Card>
      )}

      {tab === 'structures' && (
        <Card title={`Salary structures (${structures.length})`} actions={<button className="btn btn-primary btn-sm" onClick={() => openStructure(null)}><Plus size={14} /> Add structure</button>}>
          <div className="toolbar" style={{ justifyContent: 'space-between' }}>
            <div className="toolbar" style={{ marginBottom: 0 }}>
              <button className="btn btn-outline btn-sm" disabled={importing} onClick={() => fileRef.current?.click()}>
                <Upload size={14} /> {importing ? 'Importing…' : 'Import CSV / XLSX'}
              </button>
              <button className="btn btn-outline btn-sm" onClick={() => downloadSalaryFile('/payroll/structures/export?format=xlsx', 'salary_structures.xlsx')}>
                <Download size={14} /> Export
              </button>
              <button className="btn btn-outline btn-sm" onClick={() => downloadSalaryFile('/payroll/structures/template?format=xlsx', 'salary_structures_template.xlsx')}>
                <FileSpreadsheet size={14} /> Template
              </button>
              <label className="field-inline" style={{ cursor: 'pointer' }}>
                <input type="checkbox" checked={replaceExisting} onChange={(e) => setReplaceExisting(e.target.checked)} />
                Replace existing live structures
              </label>
            </div>
            <span className="sub">CSV or XLSX · matched by Employee Code / device ID</span>
          </div>
          <input ref={fileRef} type="file" accept=".csv,.xlsx,.xlsm" style={{ display: 'none' }} onChange={importStructures} />
          <Notice type="info">
            Download the <strong>template</strong> to see the accepted columns. <code>Employee Code</code> can be
            <code> DEV-111</code> or just <code>111</code>. Import updates the matching effective date, or creates a new row.
            Enable <strong>Replace existing live structures</strong> to clear all live rows before importing.
          </Notice>
          <DataTable rows={structures} emptyText="No live salary structures — import salary data or use the template" columns={[
            { label: 'Employee', render: (r) => <><span className="strong">{r.employee_name}</span><span className="sub">{r.employee_code}</span></> },
            { label: 'Effective from', render: (r) => r.effective_from || '—' },
            { label: 'Type', render: (r) => r.is_professional_fee ? <><span className="strong">Professional fees</span><span className="sub">{money(r.professional_charges)} net</span></> : 'Regular' },
            { label: 'Basic', render: (r) => r.is_professional_fee ? '—' : money(r.basic) },
            { label: 'DA', render: (r) => r.is_professional_fee ? '—' : money(r.da) },
            { label: 'HRA', render: (r) => r.is_professional_fee ? '—' : money(r.hra) },
            { label: 'Conveyance', render: (r) => r.is_professional_fee ? '—' : money(r.conveyance) },
            { label: 'Medical Allowance', render: (r) => r.is_professional_fee ? '—' : money(r.medical_allowance) },
            { label: 'Special Allowance', render: (r) => r.is_professional_fee ? '—' : money(r.special_allowance) },
            { label: 'TDS', render: (r) => money(r.is_professional_fee ? professionalTds(r) : r.income_tax) },
            { label: 'Gross', render: (r) => money(structureGross(r)) },
            { label: 'Actions', className: 'text-right', render: (r) => <button className="btn btn-outline btn-sm" onClick={() => openStructure(r)}>Edit</button> },
          ]} />
        </Card>
      )}

      {tab === 'advances' && (
        <>
          <div className="grid grid-3" style={{ marginBottom: 16 }}>
            <Stat icon={<Wallet size={19} />} label="Total advances" value={money(advancesPrincipalTotal)} />
            <Stat icon={<CheckCircle2 size={19} />} label="Recovered so far" value={money(advancesRecoveredTotal)} color="#16a34a" />
            <Stat icon={<Wallet size={19} />} label="Remaining to recover" value={money(advancesRemainingTotal)} color="#f59e0b" />
          </div>
          <Card title={`Salary advances & loans (${advances.length})`} actions={<button className="btn btn-primary btn-sm" onClick={() => openAdvance(null)}><Plus size={14} /> Add advance</button>}>
            <Notice type="info">
              Record salary advances or loans taken by employees. Payroll processing deducts the monthly amount
              (capped at the remaining balance and available net pay) and shows <strong>SALARY ADVANCE</strong> in the
              payslip deductions. <strong>Recovered</strong> and <strong>remaining to recover</strong> update
              automatically after every payroll run; re-processing a period never deducts twice.
            </Notice>
            <DataTable rows={advances} emptyText="No salary advances or loans recorded yet" columns={[
              { label: 'Employee', render: (r) => <><span className="strong">{r.employee_name}</span><span className="sub">{r.employee_code}</span></> },
              { label: 'Purpose', render: (r) => <><span className="strong">{r.title}</span>{r.notes ? <span className="sub">{r.notes}</span> : null}</> },
              { label: 'Advance', render: (r) => <span className="mono">{money(r.principal_amount)}</span> },
              { label: 'Monthly deduction', render: (r) => <><span className="mono">{money(r.monthly_installment)}</span><span className="sub">Start {r.start_date || 'immediately'}</span></> },
              { label: 'Recovered', render: (r) => <><span className="mono">{money(r.repaid_amount)}</span>{(r.opening_recovered || 0) > 0 ? <span className="sub">Opening {money(r.opening_recovered)} · Payroll {money(r.payroll_recovered)}</span> : null}</> },
              { label: 'Remaining to recover', render: (r) => <span className="strong mono">{money(r.outstanding_amount)}</span> },
              { label: 'Status', render: (r) => {
                if (r.outstanding_amount <= 0) return <Badge status="closed">Recovered</Badge>
                if (!r.is_active) return <Badge status="inactive">Paused</Badge>
                return <Badge status="active">Active</Badge>
              } },
              { label: 'Actions', className: 'text-right', render: (r) => <div className="row-actions" style={{ justifyContent: 'flex-end' }}>
                <button className="btn btn-outline btn-sm" onClick={() => openAdvance(r)}>Edit</button>
                <button className="btn btn-danger btn-sm" onClick={() => removeAdvance(r)} title="Delete"><Trash2 size={14} /> Delete</button>
              </div> },
            ]} />
          </Card>
        </>
      )}

      {tab === 'slips' && (
        <>
          <div className="toolbar">
            <div className="field-inline"><label>Payroll period</label>
              <SearchableSelect value={selectedPeriod} onChange={setSelectedPeriod} options={periods.map((p) => ({ value: p.id, label: p.name }))} placeholder="All periods" style={{ width: 220 }} />
            </div>
            <button className="btn btn-outline btn-sm" onClick={openDownloadModal}><Download size={14} /> Download multiple months</button>
            {!selfService && <button className="btn btn-outline btn-sm" disabled={busy || !periods.length} onClick={recomputeSlips} title="Recalculate the selected period (or latest period) and add newly added employees with salary structures">
              <RefreshCw size={14} /> Recompute
            </button>}
          </div>
          <div className={`grid grid-${selfService ? 2 : 3}`} style={{ marginBottom: 16 }}>
            <Stat icon={<Wallet size={19} />} label="Salary slips" value={payslips.length} />
            <Stat icon={<Wallet size={19} />} label={selfService ? 'Total net pay' : 'Total net pay'} value={money(totalNet)} color="#16a34a" />
            {!selfService && <Stat icon={<CheckCircle2 size={19} />} label="Marked paid" value={payslips.filter((p) => p.status === 'paid').length} color="#0284c7" />}
          </div>
          <Card title={selfService ? 'My salary slips' : 'Generated salary slips'}>
            <DataTable rows={payslips} emptyText={selfService ? 'No salary slips available' : 'Process a payroll period to generate live slips'} columns={[
              { label: 'Employee', render: (r) => <><span className="strong">{r.employee_name}</span><span className="sub">{r.employee_code}</span></> },
              { label: 'Paid days', render: (r) => <span className="mono">{r.net_days_paid ?? r.paid_days} / {r.total_days ?? r.working_days}</span> },
              { label: 'Gross', render: (r) => <span className="mono">{money(r.gross_salary)}</span> },
              { label: 'Advance', render: (r) => <span className="mono">{money(r.advance_deduction || 0)}</span> },
              { label: 'Deductions', render: (r) => <span className="mono">{money(r.total_deductions)}</span> },
              { label: 'Net pay', render: (r) => <span className="strong mono">{money(r.net_salary)}</span> },
              { label: 'Status', render: (r) => <Badge status={r.status} /> },
              { label: 'Actions', className: 'text-right', render: (r) => <div className="row-actions" style={{ justifyContent: 'flex-end' }}>
                <button className="btn btn-outline btn-sm" onClick={() => download(r)}><Download size={14} /> PDF</button>
                {!selfService && r.status !== 'paid' && <button className="btn btn-success btn-sm" onClick={() => markPaid(r)}>Mark paid</button>}
              </div> },
            ]} />
          </Card>
        </>
      )}

      {!selfService && <Modal open={periodModal} onClose={() => setPeriodModal(false)} title="Create payroll period"
        footer={<><button className="btn btn-outline" onClick={() => setPeriodModal(false)}>Cancel</button><button className="btn btn-primary" onClick={createPeriod}>Create period</button></>}>
        <div className="form-grid">
          <Field label="Month"><SearchableSelect value={newPeriod.month} onChange={(v) => setNewPeriod({ ...newPeriod, month: v })} options={MONTH_OPTIONS} clearable={false} /></Field>
          <Field label="Year"><input type="number" value={newPeriod.year} onChange={(e) => setNewPeriod({ ...newPeriod, year: +e.target.value })} /></Field>
        </div>
      </Modal>}

      {!selfService && <Modal open={structureModal} onClose={() => setStructureModal(false)} title={editingStructure ? 'Edit salary structure' : 'Add salary structure'} width={720}
        footer={<><button className="btn btn-outline" onClick={() => setStructureModal(false)}>Cancel</button><button className="btn btn-primary" onClick={saveStructure}>Save structure</button></>}>
        <div className="form-grid">
          <Field label="Employee" full><SearchableSelect value={structure.employee_id} onChange={(v) => setStructure({ ...structure, employee_id: v })} options={employees.map((e) => ({ value: e.id, label: `${e.employee_code} — ${e.full_name || `${e.first_name} ${e.last_name}`}` }))} placeholder="Select employee" disabled={!!editingStructure} /></Field>
          <Field label="Effective from"><input type="date" value={structure.effective_from || ''} onChange={(e) => setStructure({ ...structure, effective_from: e.target.value })} /></Field>
          <div />
          <label className="field-inline" style={{ gridColumn: '1 / -1', cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={!!structure.is_professional_fee}
              onChange={(e) => {
                const enabled = e.target.checked
                setStructure({
                  ...structure,
                  is_professional_fee: enabled,
                  tds_percentage: enabled && !Number(structure.tds_percentage) ? 10 : structure.tds_percentage,
                })
              }}
            />
            Professional fees
          </label>
          {structure.is_professional_fee && (
            <>
              <Field label="Professional fees (net salary)">
                <input type="number" step="0.01" value={structure.professional_charges || 0} onChange={(e) => setStructure({ ...structure, professional_charges: +e.target.value })} />
              </Field>
              <Field label="TDS %">
                <input type="number" step="0.01" value={structure.tds_percentage ?? 10} onChange={(e) => setStructure({ ...structure, tds_percentage: +e.target.value })} />
              </Field>
            </>
          )}
          <div className="sub" style={{ gridColumn: '1 / -1' }}>
            {structure.is_professional_fee
              ? 'Gross = professional fees (net) + TDS. Net pay stays at the professional fee amount.'
              : 'Regular salary components. Enable Professional fees to pay a fixed net amount with TDS.'}
          </div>
          {[
            ['basic', 'Basic'], ['da', 'DA'], ['hra', 'HRA'],
            ['conveyance', 'Conveyance'], ['medical_allowance', 'Medical Allowance'],
            ['special_allowance', 'Special Allowance'],
            ['provident_fund', 'Provident fund'], ['esi', 'ESI'],
            ['professional_tax', 'Professional tax'], ['income_tax', 'Income tax'],
          ].map(([key, label]) => <Field key={key} label={key === 'income_tax' && structure.is_professional_fee ? 'TDS amount (optional)' : label}><input type="number" step="0.01" disabled={structure.is_professional_fee && key !== 'income_tax'} value={structure[key] || 0} onChange={(e) => setStructure({ ...structure, [key]: +e.target.value })} /></Field>)}
        </div>
      </Modal>}

      {!selfService && <Modal open={advanceModal} onClose={() => setAdvanceModal(false)} title={editingAdvance ? 'Edit salary advance' : 'Add salary advance'}
        footer={<><button className="btn btn-outline" onClick={() => setAdvanceModal(false)}>Cancel</button><button className="btn btn-primary" onClick={saveAdvance}>Save advance</button></>}>
        <Notice type="error">{advanceError}</Notice>
        <div className="form-grid">
          <Field label="Employee" full>
            <SearchableSelect value={advanceForm.employee_id} onChange={(v) => setAdvanceForm({ ...advanceForm, employee_id: v ? +v : '' })} options={employees.map((e) => ({ value: e.id, label: `${e.employee_code} — ${e.full_name || `${e.first_name} ${e.last_name}`}` }))} placeholder="Select employee" disabled={!!editingAdvance} />
          </Field>
          <Field label="Purpose / title"><input value={advanceForm.title || ''} placeholder="Salary Advance" onChange={(e) => setAdvanceForm({ ...advanceForm, title: e.target.value })} /></Field>
          <Field label="Start deducting from"><input type="date" value={advanceForm.start_date || ''} onChange={(e) => setAdvanceForm({ ...advanceForm, start_date: e.target.value })} /></Field>
          <Field label="Total advance amount"><input type="number" step="0.01" value={advanceForm.principal_amount} onChange={(e) => setAdvanceForm({ ...advanceForm, principal_amount: e.target.value })} /></Field>
          <Field label="Already recovered (before HRMS)" hint={editingAdvance ? `Payroll recoveries already recorded: ${money(advancePayrollRecovered)}` : 'For existing advances; remaining is auto-calculated'}>
            <input type="number" step="0.01" value={advanceForm.opening_recovered} onChange={(e) => setAdvanceForm({ ...advanceForm, opening_recovered: e.target.value })} />
          </Field>
          <Field label="Monthly deduction" hint="Leave blank to recover the full remaining amount in the next payroll run">
            <input type="number" step="0.01" value={advanceForm.monthly_installment} onChange={(e) => setAdvanceForm({ ...advanceForm, monthly_installment: e.target.value })} />
          </Field>
          <Field label="Notes" full><input value={advanceForm.notes || ''} onChange={(e) => setAdvanceForm({ ...advanceForm, notes: e.target.value })} /></Field>
          <div style={{ gridColumn: '1 / -1', padding: 12, border: '1px solid var(--slate-200)', borderRadius: 10, background: 'var(--slate-50)' }}>
            <div className="kv-grid">
              <div><span>Recovered (opening + payroll)</span><strong>{money(advancePreview.recovered)}</strong></div>
              <div><span>Remaining to recover</span><strong>{money(advancePreview.remaining)}</strong></div>
              <div><span>Monthly deduction</span><strong>{money(advancePreview.installment)}</strong></div>
              <div>
                <span>Recovery plan</span>
                <strong>{advancePreview.installments ? `${advancePreview.installments} installment${advancePreview.installments > 1 ? 's' : ''}` : '—'}</strong>
                {advancePreview.installments > 1 && <span>Last installment {money(advancePreview.last)}</span>}
              </div>
            </div>
          </div>
          <label className="field-inline" style={{ gridColumn: '1 / -1', cursor: 'pointer' }}>
            <input type="checkbox" checked={!!advanceForm.is_active} onChange={(e) => setAdvanceForm({ ...advanceForm, is_active: e.target.checked })} />
            Active — deduct automatically in payroll
          </label>
          <div className="sub" style={{ gridColumn: '1 / -1' }}>
            Payroll deducts at most the remaining balance and available net pay. Existing slips update when you recompute the period.
          </div>
        </div>
      </Modal>}

      <Modal open={downloadModal} onClose={() => setDownloadModal(false)} title="Download salary slips"
        footer={<>
          <button className="btn btn-outline" onClick={() => setDownloadModal(false)}>Cancel</button>
          <button className="btn btn-primary" disabled={downloading} onClick={downloadMultiple}>
            {downloading ? 'Preparing ZIP…' : 'Download ZIP'}
          </button>
        </>}>
        <Notice type="info">Select one or more payroll periods. Leave all unchecked to download every available month.</Notice>
        <div style={{ display: 'grid', gap: 8, maxHeight: 280, overflowY: 'auto' }}>
          {periods.map((p) => (
            <label key={p.id} className="field-inline" style={{ cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={downloadPeriods.includes(p.id)}
                onChange={(e) => setDownloadPeriods(
                  e.target.checked ? [...downloadPeriods, p.id] : downloadPeriods.filter((id) => id !== p.id),
                )}
              />
              {p.name}
            </label>
          ))}
          {!periods.length && <span className="sub">No payroll periods available yet.</span>}
        </div>
        {!selfService && <div style={{ marginTop: 14 }}>
          <label className="field-inline" style={{ cursor: 'pointer' }}>
            <input type="checkbox" checked={includeDemo} onChange={(e) => setIncludeDemo(e.target.checked)} />
            Include demo slips
          </label>
        </div>}
      </Modal>
    </>
  )
}
