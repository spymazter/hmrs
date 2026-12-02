import { useEffect, useMemo, useState } from 'react'
import {
  CheckCircle2, Download, Eye, FileText, LayoutTemplate as TemplateIcon, Plus, Send, Settings2,
} from 'lucide-react'
import api, { errorMessage } from '../api'
import { useAuth } from '../context/AuthContext'
import {
  Badge, Card, DataTable, Field, Modal, Notice, PageHead, SearchableSelect, fmtDate, todayStr,
} from '../components/ui'

const EMPTY_FORM = {
  letter_type: 'appointment', template_id: '', employee_id: '',
  candidate_name: '', candidate_email: '', candidate_phone: '', candidate_address: '',
  designation: '', department: '', location: '', ctc: '', probation_months: '',
  joining_date: '', offer_valid_until: '', letter_number: '', issue_date: todayStr(),
}

export default function Letters() {
  const { has } = useAuth()
  const canManage = has('letter.manage')
  const canApprove = has('letter.approve')
  const [tab, setTab] = useState('appointment')
  const [rows, setRows] = useState([])
  const [meta, setMeta] = useState({ templates: [], settings: {}, employees: [] })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [formOpen, setFormOpen] = useState(false)
  const [form, setForm] = useState(EMPTY_FORM)
  const [source, setSource] = useState('employee')
  const [templateOpen, setTemplateOpen] = useState(false)
  const [templateId, setTemplateId] = useState('')
  const [templateDraft, setTemplateDraft] = useState({ name: '', letter_type: 'appointment', body: '', is_active: true })
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [settingsDraft, setSettingsDraft] = useState({ company_name: '', company_address: '', signatory_name: '', signatory_designation: '' })
  const [preview, setPreview] = useState(null)
  const [busy, setBusy] = useState(false)

  const load = async () => {
    setLoading(true)
    try {
      const [letters, response] = await Promise.all([
        api.get('/letters'), api.get('/letters/meta'),
      ])
      setRows(letters.data)
      setMeta(response.data)
      setSettingsDraft({ ...settingsDraft, ...response.data.settings })
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [])

  const templates = useMemo(
    () => meta.templates.filter((item) => item.letter_type === tab && item.is_active),
    [meta.templates, tab],
  )
  const visibleRows = useMemo(() => rows.filter((row) => row.letter_type === tab), [rows, tab])

  const openForm = () => {
    const initialSource = tab === 'offer' ? 'new' : 'employee'
    setSource(initialSource)
    setForm({ ...EMPTY_FORM, issue_date: todayStr(), letter_type: tab, template_id: templates[0]?.id || '' })
    setError('')
    setNotice('')
    setFormOpen(true)
  }

  const setField = (key, value) => setForm((current) => ({ ...current, [key]: value }))

  const selectEmployee = (id) => {
    const employee = meta.employees.find((item) => item.id === id)
    setForm((current) => ({
      ...current,
      employee_id: id,
      candidate_name: employee?.name || '',
      designation: employee?.designation || '',
      department: employee?.department || '',
      location: employee?.location || '',
      ctc: employee?.ctc ?? '',
      joining_date: employee?.date_of_joining || '',
    }))
  }

  const changeSource = (mode) => {
    setSource(mode)
    setForm((current) => mode === 'new'
      ? {
        ...current,
        employee_id: '', candidate_name: '', candidate_email: '', candidate_phone: '',
        candidate_address: '', designation: '', department: '', location: '',
        ctc: '', probation_months: '', joining_date: '',
      }
      : {
        ...current,
        candidate_name: '', candidate_email: '', candidate_phone: '', candidate_address: '',
      })
  }

  const createLetter = async () => {
    setBusy(true); setError('')
    try {
      const payload = {
        ...form,
        employee_id: form.employee_id || null,
        template_id: Number(form.template_id),
        ctc: form.ctc === '' ? null : Number(form.ctc),
        probation_months: form.probation_months === '' ? null : Number(form.probation_months),
      }
      await api.post('/letters', payload)
      setFormOpen(false)
      setNotice('Letter request created — HR/admin approval is required before generation')
      load()
    } catch (err) { setError(errorMessage(err)) } finally { setBusy(false) }
  }

  const action = async (row, name, success) => {
    setBusy(true); setError('')
    try {
      await api.post(`/letters/${row.id}/${name}`)
      setNotice(success)
      load()
    } catch (err) { setError(errorMessage(err)) } finally { setBusy(false) }
  }

  const openPreview = async (row) => {
    setError('')
    try {
      const response = await api.get(`/letters/${row.id}`)
      setPreview(response.data)
    } catch (err) { setError(errorMessage(err)) }
  }

  const download = async (row) => {
    setError('')
    try {
      const response = await api.get(`/letters/${row.id}/pdf`, { responseType: 'blob' })
      const url = URL.createObjectURL(new Blob([response.data], { type: 'application/pdf' }))
      const link = document.createElement('a')
      link.href = url
      link.download = `letter-${row.id}.pdf`
      link.click()
      URL.revokeObjectURL(url)
    } catch (err) { setError(errorMessage(err)) }
  }

  const openTemplate = (template) => {
    setTemplateDraft(template
      ? { ...template }
      : { name: '', letter_type: tab, body: `<p>Dear {{${tab === 'offer' ? 'candidate_name' : 'employee_name'}}},</p>`, is_active: true })
    setTemplateId(template?.id || '')
    setTemplateOpen(true)
  }

  const saveTemplate = async () => {
    setBusy(true); setError('')
    try {
      const payload = {
        name: templateDraft.name, letter_type: templateDraft.letter_type,
        body: templateDraft.body, is_active: templateDraft.is_active,
      }
      if (templateId) await api.put(`/letters/templates/${templateId}`, payload)
      else await api.post('/letters/templates', payload)
      setTemplateOpen(false)
      setNotice('Letter template saved')
      load()
    } catch (err) { setError(errorMessage(err)) } finally { setBusy(false) }
  }

  const removeTemplate = async () => {
    if (!templateId || !window.confirm('Delete this template? Existing letters keep their snapshot.')) return
    try {
      await api.delete(`/letters/templates/${templateId}`)
      setTemplateOpen(false)
      setNotice('Template deleted')
      load()
    } catch (err) { setError(errorMessage(err)) }
  }

  const saveSettings = async () => {
    setBusy(true); setError('')
    try {
      await api.put('/letters/settings', settingsDraft)
      setSettingsOpen(false)
      setNotice('Company letterhead settings saved')
      load()
    } catch (err) { setError(errorMessage(err)) } finally { setBusy(false) }
  }

  const columns = [
    { label: 'Reference', render: (row) => <><strong>{row.letter_number || `LTR-${row.id}`}</strong><div className="muted">{fmtDate(row.issue_date)}</div></> },
    { label: 'Employee / joinee', render: (row) => <><strong>{row.employee_name || row.candidate_name || '—'}</strong><div className="muted">{row.employee_code || row.candidate_email || '—'}</div></> },
    { label: 'Designation', render: (row) => row.designation || '—' },
    { label: 'Joining', render: (row) => fmtDate(row.joining_date) },
    { label: 'Status', render: (row) => <Badge status={row.status}>{row.status.replace(/_/g, ' ')}</Badge> },
    {
      label: 'Actions', className: 'text-right',
      render: (row) => (
        <span style={{ display: 'inline-flex', gap: 6, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
          <button className="btn btn-outline btn-sm" onClick={() => openPreview(row)}><Eye size={14} /> Preview</button>
          {canApprove && row.status === 'pending_approval' && (
            <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => action(row, 'approve', 'Letter approved')}><CheckCircle2 size={14} /> Approve</button>
          )}
          {canManage && row.status === 'approved' && (
            <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => action(row, 'generate', 'PDF generated')}><FileText size={14} /> Generate</button>
          )}
          {row.pdf_filename && (
            <>
              <button className="btn btn-outline btn-sm" onClick={() => download(row)}><Download size={14} /> PDF</button>
              {canManage && row.status === 'generated' && (
                <button className="btn btn-outline btn-sm" disabled={busy} onClick={() => action(row, 'send', 'Letter marked sent')}><Send size={14} /> Sent</button>
              )}
            </>
          )}
        </span>
      ),
    },
  ]

  return (
    <>
      <PageHead
        title="HR letters"
        subtitle="Versioned templates, HR/admin approval and frozen PDF snapshots"
        actions={canManage && (
          <>
            <button className="btn btn-outline" onClick={() => setSettingsOpen(true)}><Settings2 size={15} /> Letterhead</button>
            <button className="btn btn-outline" onClick={() => openTemplate()}><TemplateIcon size={15} /> Templates</button>
            <button className="btn btn-primary" onClick={openForm}><Plus size={15} /> New letter</button>
          </>
        )}
      />
      <Notice type="error">{error}</Notice>
      <Notice type="success">{notice}</Notice>
      <Notice type="info">
        Workflow: create request → HR/admin approval → generate PDF from the frozen template snapshot → mark sent / employee downloads from My portal.
      </Notice>

      <div className="toolbar" style={{ marginBottom: 12 }}>
        <button className={`btn btn-sm ${tab === 'appointment' ? 'btn-primary' : 'btn-outline'}`} onClick={() => setTab('appointment')}>Appointment letters</button>
        <button className={`btn btn-sm ${tab === 'offer' ? 'btn-primary' : 'btn-outline'}`} onClick={() => setTab('offer')}>Offer letters</button>
      </div>

      <Card>
        <DataTable
          columns={columns}
          rows={visibleRows}
          loading={loading}
          emptyText={`No ${tab} letters yet — create one to get started`}
        />
      </Card>

      <Modal
        open={formOpen}
        onClose={() => setFormOpen(false)}
        title={`New ${tab} letter`}
        width={760}
        footer={<>
          <button className="btn btn-outline" onClick={() => setFormOpen(false)}>Cancel</button>
          <button className="btn btn-primary" disabled={busy} onClick={createLetter}>Create request</button>
        </>}
      >
        <div className="form-grid">
          <Field label="Template" full>
            <SearchableSelect value={form.template_id} onChange={(v) => setField('template_id', v)}
              options={templates.map((t) => ({ value: t.id, label: `${t.name} (v${t.version})` }))}
              placeholder="Select template" clearable={false} />
          </Field>
          {tab === 'offer' && (
            <Field label="Letter for" full>
              <SearchableSelect
                value={source}
                onChange={changeSource}
                clearable={false}
                options={[{ value: 'employee', label: 'Existing employee in master' }, { value: 'new', label: 'New joinee' }]}
                placeholder="Select source"
              />
            </Field>
          )}
          {source === 'employee' ? (
            <Field label="Employee" full>
              <SearchableSelect value={form.employee_id} onChange={selectEmployee}
                options={meta.employees.map((e) => ({ value: e.id, label: `${e.employee_code} — ${e.name}` }))}
                placeholder="Select employee" />
            </Field>
          ) : (
            <>
              <Field label="New joinee name" full><input value={form.candidate_name} onChange={(e) => setField('candidate_name', e.target.value)} /></Field>
              <Field label="Email"><input value={form.candidate_email} onChange={(e) => setField('candidate_email', e.target.value)} /></Field>
              <Field label="Phone"><input value={form.candidate_phone} onChange={(e) => setField('candidate_phone', e.target.value)} /></Field>
              <Field label="Address" full><textarea rows="2" value={form.candidate_address} onChange={(e) => setField('candidate_address', e.target.value)} /></Field>
            </>
          )}
          <Field label="Designation"><input value={form.designation} onChange={(e) => setField('designation', e.target.value)} /></Field>
          <Field label="Department"><input value={form.department} onChange={(e) => setField('department', e.target.value)} /></Field>
          <Field label="Location"><input value={form.location} onChange={(e) => setField('location', e.target.value)} /></Field>
          <Field label="CTC (annual)"><input type="number" min="0" value={form.ctc} onChange={(e) => setField('ctc', e.target.value)} /></Field>
          <Field label="Probation (months)"><input type="number" min="0" value={form.probation_months} onChange={(e) => setField('probation_months', e.target.value)} /></Field>
          <Field label="Joining date"><input type="date" value={form.joining_date} onChange={(e) => setField('joining_date', e.target.value)} /></Field>
          {tab === 'offer' && (
            <Field label="Offer valid until"><input type="date" value={form.offer_valid_until} onChange={(e) => setField('offer_valid_until', e.target.value)} /></Field>
          )}
          <Field label="Letter number"><input value={form.letter_number} onChange={(e) => setField('letter_number', e.target.value)} placeholder="Auto if blank" /></Field>
          <Field label="Issue date"><input type="date" value={form.issue_date} onChange={(e) => setField('issue_date', e.target.value)} /></Field>
        </div>
        <p className="muted" style={{ fontSize: 12 }}>
          Name, designation, joining date and CTC are required for generation. HR/admin must approve the request before the PDF can be generated.
        </p>
      </Modal>

      <Modal
        open={templateOpen}
        onClose={() => setTemplateOpen(false)}
        title="Letter templates"
        width={820}
        footer={<>
          {templateId && <button className="btn btn-danger" onClick={removeTemplate}>Delete</button>}
          <button className="btn btn-outline" onClick={() => setTemplateOpen(false)}>Cancel</button>
          <button className="btn btn-primary" disabled={busy} onClick={saveTemplate}>Save template</button>
        </>}
      >
        <div className="toolbar">
          <SearchableSelect
            value={templateId || 'new'}
            onChange={(value) => {
              if (value === 'new') openTemplate()
              else {
                const found = meta.templates.find((t) => t.id === value)
                setTemplateId(value)
                setTemplateDraft(found ? { ...found } : templateDraft)
              }
            }}
            options={[{ value: 'new', label: '+ New template' }, ...meta.templates.map((t) => ({ value: t.id, label: `${t.name} — ${t.letter_type} (v${t.version})` }))]}
            placeholder="Select template"
          />
        </div>
        <div className="form-grid">
          <Field label="Template name"><input value={templateDraft.name} onChange={(e) => setTemplateDraft({ ...templateDraft, name: e.target.value })} /></Field>
          <Field label="Letter type">
            <SearchableSelect value={templateDraft.letter_type} clearable={false}
              onChange={(v) => setTemplateDraft({ ...templateDraft, letter_type: v })}
              options={[{ value: 'appointment', label: 'Appointment' }, { value: 'offer', label: 'Offer' }]} />
          </Field>
          <Field label="Body (HTML with {{tokens}})" full>
            <textarea rows="12" value={templateDraft.body} onChange={(e) => setTemplateDraft({ ...templateDraft, body: e.target.value })}
              style={{ fontFamily: 'monospace', fontSize: 12 }} />
          </Field>
        </div>
        <p className="muted" style={{ fontSize: 12 }}>
          Available tokens: employee_name, candidate_name, employee_code, designation, department, location, joining_date,
          ctc, probation_months, confirmation_date, father_name, pan_number, aadhaar_number, bank_name, bank_account,
          bank_ifsc, company_name, company_address, signatory_name, signatory_designation, letter_number, issue_date,
          offer_valid_until. Saving changes creates a new version; generated letters keep the old snapshot.
        </p>
      </Modal>

      <Modal
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        title="Company letterhead"
        width={620}
        footer={<>
          <button className="btn btn-outline" onClick={() => setSettingsOpen(false)}>Cancel</button>
          <button className="btn btn-primary" disabled={busy} onClick={saveSettings}>Save</button>
        </>}
      >
        <div className="form-grid">
          <Field label="Company name" full><input value={settingsDraft.company_name} onChange={(e) => setSettingsDraft({ ...settingsDraft, company_name: e.target.value })} /></Field>
          <Field label="Company address" full><textarea rows="3" value={settingsDraft.company_address} onChange={(e) => setSettingsDraft({ ...settingsDraft, company_address: e.target.value })} /></Field>
          <Field label="Signatory name"><input value={settingsDraft.signatory_name} onChange={(e) => setSettingsDraft({ ...settingsDraft, signatory_name: e.target.value })} /></Field>
          <Field label="Signatory designation"><input value={settingsDraft.signatory_designation} onChange={(e) => setSettingsDraft({ ...settingsDraft, signatory_designation: e.target.value })} /></Field>
        </div>
      </Modal>

      <Modal
        open={!!preview}
        onClose={() => setPreview(null)}
        title={preview ? `${preview.letter_number || `Letter ${preview.id}`} — preview` : 'Letter preview'}
        width={820}
        footer={<>
          {preview?.pdf_filename && <button className="btn btn-outline" onClick={() => download(preview)}><Download size={15} /> Download PDF</button>}
          <button className="btn btn-outline" onClick={() => setPreview(null)}>Close</button>
        </>}
      >
        <div style={{ border: '1px solid var(--slate-200)', borderRadius: 8, padding: 24, minHeight: 240 }}
          dangerouslySetInnerHTML={{ __html: preview?.preview || '' }} />
      </Modal>
    </>
  )
}
