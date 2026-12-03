import { useEffect, useMemo, useState } from 'react'
import {
  CheckCircle2, Download, Eye, Plus, RefreshCw, Star, XCircle,
} from 'lucide-react'
import api, { errorMessage } from '../api'
import { useAuth } from '../context/AuthContext'
import {
  Badge, Card, DataTable, Field, Modal, Notice, PageHead, SearchableSelect, fmtDate, todayStr,
} from '../components/ui'

const RATINGS = [1, 1.5, 2, 2.5, 3, 3.5, 4, 4.5, 5]
const STATUS_LABEL = {
  pending_self: 'Self review',
  pending_manager: 'Manager review',
  pending_hr: 'HR sign-off',
  finalized: 'Finalized',
}
const REVIEW_TITLES = {
  self: 'Submit self-review',
  manager: 'Manager review',
  finalize: 'HR final sign-off',
  view: 'Appraisal details',
}

function defaultEnd() {
  const day = new Date()
  day.setDate(day.getDate() + 30)
  return day.toISOString().slice(0, 10)
}

function ratingText(value) {
  return value === null || value === undefined || value === '' ? '—' : `${value} / 5`
}

function SummaryBlock({ title, rating, summary }) {
  if (!rating && !summary) return null
  return (
    <div style={{ marginBottom: 14 }}>
      <div className="strong">{title}</div>
      <div className="muted" style={{ marginBottom: 4 }}>Rating: {ratingText(rating)}</div>
      <div style={{ whiteSpace: 'pre-wrap' }}>{summary || 'No written comment.'}</div>
    </div>
  )
}

export default function Appraisals() {
  const { user, has } = useAuth()
  const canFinal = has('appraisal.final')
  const canManage = has('appraisal.manage')
  const canSelf = has('appraisal.self')

  const [meta, setMeta] = useState({ cycles: [], today: '' })
  const [cycleId, setCycleId] = useState('')
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)

  const [cycleOpen, setCycleOpen] = useState(false)
  const [editingCycle, setEditingCycle] = useState(null)
  const [cycleForm, setCycleForm] = useState({
    name: '', from_date: todayStr(), to_date: defaultEnd(),
  })

  const [review, setReview] = useState(null)
  const [reviewForm, setReviewForm] = useState({
    rating: '', summary: '', increment: '', designation: '', effective_date: '',
  })

  const currentCycle = useMemo(
    () => meta.cycles.find((cycle) => String(cycle.id) === String(cycleId)) || null,
    [meta.cycles, cycleId],
  )

  const loadRows = async (id) => {
    if (!id) {
      setRows([])
      return
    }
    const response = await api.get('/appraisals', { params: { cycle_id: id } })
    setRows(response.data)
  }

  const load = async (preferredId) => {
    setLoading(true)
    setError('')
    try {
      const response = await api.get('/appraisals/meta')
      const cycles = response.data.cycles || []
      setMeta(response.data)
      const wanted = preferredId
        && cycles.some((cycle) => String(cycle.id) === String(preferredId))
        ? String(preferredId)
        : String(
          (cycles.find((cycle) => cycle.status === 'active') || cycles[0])?.id || '',
        )
      setCycleId(wanted)
      await loadRows(wanted)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [])

  const selectCycle = async (value) => {
    setCycleId(String(value || ''))
    setLoading(true)
    setError('')
    try {
      await loadRows(value)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setLoading(false)
    }
  }

  const openCycleForm = (cycle) => {
    setEditingCycle(cycle || null)
    setCycleForm(cycle
      ? { name: cycle.name, from_date: cycle.from_date, to_date: cycle.to_date }
      : { name: '', from_date: todayStr(), to_date: defaultEnd() })
    setError('')
    setNotice('')
    setCycleOpen(true)
  }

  const saveCycle = async () => {
    setBusy(true)
    setError('')
    try {
      const payload = {
        name: cycleForm.name,
        from_date: cycleForm.from_date,
        to_date: cycleForm.to_date,
      }
      let nextId = editingCycle?.id
      if (editingCycle) {
        await api.put(`/appraisals/cycles/${editingCycle.id}`, payload)
      } else {
        const response = await api.post('/appraisals/cycles', payload)
        nextId = response.data.id
      }
      setCycleOpen(false)
      setNotice(editingCycle
        ? 'Appraisal cycle updated'
        : 'Appraisal cycle created as a draft — activate it to open the window')
      await load(nextId)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const cycleAction = async (cycle, action, message) => {
    if (action === 'delete' && !window.confirm(`Delete the draft cycle “${cycle.name}”?`)) return
    setBusy(true)
    setError('')
    try {
      if (action === 'delete') {
        await api.delete(`/appraisals/cycles/${cycle.id}`)
      } else {
        const response = await api.post(`/appraisals/cycles/${cycle.id}/${action}`)
        if (action === 'sync') {
          const created = response.data.participants_created
          setNotice(`${created} participant${created === 1 ? '' : 's'} added to this cycle`)
          await load(cycle.id)
          return
        }
      }
      setNotice(message)
      await load(action === 'delete' ? undefined : cycle.id)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const openReview = (mode, row) => {
    setReview({ mode, row })
    setReviewForm({
      rating: mode === 'self'
        ? (row.self_rating ?? '')
        : mode === 'manager'
          ? (row.manager_rating ?? '')
          : (row.hr_rating ?? ''),
      summary: mode === 'self'
        ? (row.self_summary || '')
        : mode === 'manager'
          ? (row.manager_summary || '')
          : (row.hr_summary || ''),
      increment: row.recommended_increment_pct ?? '',
      designation: row.revised_designation || '',
      effective_date: row.effective_date || '',
    })
    setError('')
    setNotice('')
  }

  const submitReview = async () => {
    if (!review || reviewForm.rating === '') {
      setError('Select a rating before submitting')
      return
    }
    setBusy(true)
    setError('')
    try {
      const base = `/appraisals/${review.row.id}`
      if (review.mode === 'self') {
        await api.post(`${base}/self`, {
          self_rating: Number(reviewForm.rating),
          self_summary: reviewForm.summary,
        })
      } else if (review.mode === 'manager') {
        await api.post(`${base}/manager`, {
          manager_rating: Number(reviewForm.rating),
          manager_summary: reviewForm.summary,
        })
      } else {
        await api.post(`${base}/finalize`, {
          hr_rating: Number(reviewForm.rating),
          hr_summary: reviewForm.summary,
          recommended_increment_pct: reviewForm.increment === ''
            ? null
            : Number(reviewForm.increment),
          revised_designation: reviewForm.designation || null,
          effective_date: reviewForm.effective_date || null,
        })
      }
      setReview(null)
      setNotice(review.mode === 'finalize'
        ? 'Appraisal finalized and PDF generated'
        : 'Review submitted')
      await load(cycleId)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const download = async (row) => {
    setError('')
    try {
      const response = await api.get(`/appraisals/${row.id}/pdf`, { responseType: 'blob' })
      const url = URL.createObjectURL(new Blob([response.data], { type: 'application/pdf' }))
      const link = document.createElement('a')
      link.href = url
      link.download = `appraisal-${row.employee_code || row.id}.pdf`
      link.click()
      URL.revokeObjectURL(url)
    } catch (err) {
      setError(errorMessage(err))
    }
  }

  const canReviewRow = (row) => (
    canFinal || (canManage && Boolean(user?.employee_id) && row.manager_id === user.employee_id)
  )

  const windowOpen = Boolean(currentCycle?.window_open)

  const cycleColumns = [
    {
      label: 'Cycle',
      render: (row) => (
        <>
          <strong>{row.name}</strong>
          <div className="muted">{row.year || fmtDate(row.from_date)}</div>
        </>
      ),
    },
    {
      label: 'Window',
      render: (row) => `${fmtDate(row.from_date)} → ${fmtDate(row.to_date)}`,
    },
    {
      label: 'Status',
      render: (row) => <Badge status={row.status}>{row.status}</Badge>,
    },
    {
      label: 'Progress',
      render: (row) => `${row.finalized}/${row.total} finalized`,
    },
    {
      label: 'Actions',
      className: 'text-right',
      render: (row) => (
        <span style={{ display: 'inline-flex', gap: 6, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
          <button className="btn btn-outline btn-sm" onClick={() => selectCycle(row.id)}>
            <Eye size={14} /> Open
          </button>
          {row.status === 'draft' && (
            <>
              <button className="btn btn-outline btn-sm" disabled={busy} onClick={() => openCycleForm(row)}>
                Edit
              </button>
              <button className="btn btn-primary btn-sm" disabled={busy}
                onClick={() => cycleAction(row, 'activate', 'Cycle activated — employee self-reviews are now available inside the window')}>
                <CheckCircle2 size={14} /> Activate
              </button>
              <button className="btn btn-danger btn-sm" disabled={busy}
                onClick={() => cycleAction(row, 'delete', 'Draft cycle deleted')}>
                Delete
              </button>
            </>
          )}
          {row.status === 'active' && (
            <>
              <button className="btn btn-outline btn-sm" disabled={busy} onClick={() => openCycleForm(row)}>
                Edit window
              </button>
              <button className="btn btn-outline btn-sm" disabled={busy}
                onClick={() => cycleAction(row, 'sync', 'Participants synced')}>
                <RefreshCw size={14} /> Sync
              </button>
              <button className="btn btn-danger btn-sm" disabled={busy}
                onClick={() => cycleAction(row, 'close', 'Cycle closed')}>
                <XCircle size={14} /> Close
              </button>
            </>
          )}
        </span>
      ),
    },
  ]

  const columns = [
    {
      label: 'Employee',
      render: (row) => (
        <>
          <strong>{row.employee_name || '—'}</strong>
          <div className="muted">
            {row.employee_code || '—'}
            {row.manager_name ? ` · Manager: ${row.manager_name}` : ''}
          </div>
        </>
      ),
    },
    { label: 'Designation', render: (row) => row.designation || '—' },
    { label: 'Self', render: (row) => ratingText(row.self_rating) },
    { label: 'Manager', render: (row) => ratingText(row.manager_rating) },
    { label: 'HR', render: (row) => ratingText(row.hr_rating) },
    {
      label: 'Status',
      render: (row) => <Badge status={row.status}>{STATUS_LABEL[row.status] || row.status}</Badge>,
    },
    {
      label: 'Actions',
      className: 'text-right',
      render: (row) => (
        <span style={{ display: 'inline-flex', gap: 6, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
          <button className="btn btn-outline btn-sm" onClick={() => openReview('view', row)}>
            <Eye size={14} /> View
          </button>
          {windowOpen && canSelf && row.status === 'pending_self'
            && row.employee_id === user?.employee_id && (
              <button className="btn btn-primary btn-sm" onClick={() => openReview('self', row)}>
                <Star size={14} /> Self review
              </button>
            )}
          {windowOpen && row.status === 'pending_manager' && canReviewRow(row) && (
            <button className="btn btn-primary btn-sm" onClick={() => openReview('manager', row)}>
              <Star size={14} /> Manager review
            </button>
          )}
          {windowOpen && canFinal && row.status === 'pending_hr' && (
            <button className="btn btn-primary btn-sm" onClick={() => openReview('finalize', row)}>
              <CheckCircle2 size={14} /> Finalize
            </button>
          )}
          {row.status === 'finalized' && row.pdf_filename && (
            <button className="btn btn-outline btn-sm" onClick={() => download(row)}>
              <Download size={14} /> PDF
            </button>
          )}
        </span>
      ),
    },
  ]

  const cycleOptions = meta.cycles.map((cycle) => ({
    value: cycle.id,
    label: `${cycle.name} · ${fmtDate(cycle.from_date)} – ${fmtDate(cycle.to_date)} (${cycle.status})`,
  }))

  return (
    <>
      <PageHead
        title="Appraisals"
        subtitle="Annual self-review, manager review and HR sign-off"
        actions={canFinal && (
          <button className="btn btn-primary" onClick={() => openCycleForm()}>
            <Plus size={15} /> New cycle
          </button>
        )}
      />
      <Notice type="error">{error}</Notice>
      <Notice type="success">{notice}</Notice>
      <Notice type="info">
        HR/admin sets one appraisal window per year. Self-review, manager review and HR final
        sign-off are available only between the start and end dates of an active cycle.
      </Notice>

      {canFinal && (
        <div style={{ marginBottom: 16 }}>
          <Card
            title="Appraisal cycles"
            subtitle="One cycle per year; activate it to open the HR-defined window and create appraisals for active employees"
          >
            <DataTable
              columns={cycleColumns}
              rows={meta.cycles}
              loading={loading}
              emptyText="No appraisal cycles yet — create one to open this year's window"
            />
          </Card>
        </div>
      )}

      <Card
        title="Reviews"
        subtitle={currentCycle
          ? `${currentCycle.name} · ${fmtDate(currentCycle.from_date)} to ${fmtDate(currentCycle.to_date)}`
          : 'No appraisal cycle available'}
        actions={
          meta.cycles.length > 0 && (
            <SearchableSelect
              value={cycleId}
              onChange={selectCycle}
              options={cycleOptions}
              placeholder="Select cycle"
              clearable={false}
              style={{ width: 330 }}
            />
          )
        }
      >
        {!currentCycle && (
          <Notice type="info">
            No appraisal cycle is available yet. HR/admin will publish the annual window.
          </Notice>
        )}
        {currentCycle && !windowOpen && (
          <Notice type="info">
            {currentCycle.status === 'draft'
              ? 'This cycle is still a draft. HR/admin must activate it before reviews begin.'
              : currentCycle.status === 'closed'
                ? 'This cycle is closed. Reviews and sign-off are no longer available.'
                : `The appraisal window is not open today. It runs from ${fmtDate(currentCycle.from_date)} to ${fmtDate(currentCycle.to_date)}.`}
          </Notice>
        )}
        <DataTable
          columns={columns}
          rows={rows}
          loading={loading}
          emptyText="No appraisals for this cycle"
        />
      </Card>

      <Modal
        open={cycleOpen}
        onClose={() => setCycleOpen(false)}
        title={editingCycle ? 'Edit appraisal cycle' : 'New appraisal cycle'}
        footer={<>
          <button className="btn btn-outline" onClick={() => setCycleOpen(false)}>Cancel</button>
          <button className="btn btn-primary" disabled={busy} onClick={saveCycle}>
            {editingCycle ? 'Save changes' : 'Create draft'}
          </button>
        </>}
      >
        <div className="form-grid">
          <Field label="Cycle name" full hint="Leave blank to use the start year, e.g. Appraisal 2026">
            <input value={cycleForm.name} onChange={(e) => setCycleForm({ ...cycleForm, name: e.target.value })} />
          </Field>
          <Field label="Window starts">
            <input type="date" value={cycleForm.from_date}
              onChange={(e) => setCycleForm({ ...cycleForm, from_date: e.target.value })} />
          </Field>
          <Field label="Window ends">
            <input type="date" value={cycleForm.to_date}
              onChange={(e) => setCycleForm({ ...cycleForm, to_date: e.target.value })} />
          </Field>
        </div>
        <p className="muted" style={{ fontSize: 12 }}>
          The start year identifies the annual cycle, so only one cycle can be created for that year.
          The cycle starts as a draft; activate it when the window is ready.
        </p>
      </Modal>

      <Modal
        open={!!review}
        onClose={() => setReview(null)}
        title={review ? REVIEW_TITLES[review.mode] : 'Appraisal'}
        width={720}
        footer={review?.mode === 'view' ? (
          <button className="btn btn-outline" onClick={() => setReview(null)}>Close</button>
        ) : (
          <>
            <button className="btn btn-outline" onClick={() => setReview(null)}>Cancel</button>
            <button className="btn btn-primary" disabled={busy} onClick={submitReview}>
              {review?.mode === 'self'
                ? 'Submit self-review'
                : review?.mode === 'manager'
                  ? 'Save manager review'
                  : 'Finalize and generate PDF'}
            </button>
          </>
        )}
      >
        {review && (
          <>
            <div className="form-grid">
              <Field label="Employee">
                <div className="strong">{review.row.employee_name} ({review.row.employee_code})</div>
              </Field>
              <Field label="Cycle">
                <div className="strong">{review.row.cycle_name}</div>
              </Field>
              <Field label="Designation">
                <div>{review.row.designation || '—'}</div>
              </Field>
              <Field label="Manager">
                <div>{review.row.manager_name || '—'}</div>
              </Field>
            </div>

            {review.mode === 'view' ? (
              <>
                <SummaryBlock title="Self review" rating={review.row.self_rating} summary={review.row.self_summary} />
                <SummaryBlock title="Manager review" rating={review.row.manager_rating} summary={review.row.manager_summary} />
                <SummaryBlock title="HR final review" rating={review.row.hr_rating} summary={review.row.hr_summary} />
                <div className="form-grid">
                  <Field label="Recommended increment">
                    <div>{review.row.recommended_increment_pct ?? '—'}{review.row.recommended_increment_pct != null ? '%' : ''}</div>
                  </Field>
                  <Field label="Revised designation">
                    <div>{review.row.revised_designation || '—'}</div>
                  </Field>
                  <Field label="Effective date">
                    <div>{fmtDate(review.row.effective_date)}</div>
                  </Field>
                  <Field label="Finalized on">
                    <div>{review.row.finalized_at ? String(review.row.finalized_at).slice(0, 10) : '—'}</div>
                  </Field>
                </div>
              </>
            ) : (
              <>
                {review.mode !== 'self' && (
                  <SummaryBlock
                    title="Self review"
                    rating={review.row.self_rating}
                    summary={review.row.self_summary}
                  />
                )}
                {review.mode === 'finalize' && (
                  <SummaryBlock
                    title="Manager review"
                    rating={review.row.manager_rating}
                    summary={review.row.manager_summary}
                  />
                )}
                <div className="form-grid">
                  <Field label={review.mode === 'self'
                    ? 'Self rating'
                    : review.mode === 'manager' ? 'Manager rating' : 'HR rating'}>
                    <select value={reviewForm.rating}
                      onChange={(e) => setReviewForm({ ...reviewForm, rating: e.target.value })}>
                      <option value="">Select rating</option>
                      {RATINGS.map((rating) => (
                        <option key={rating} value={rating}>{rating} / 5</option>
                      ))}
                    </select>
                  </Field>
                  {review.mode === 'finalize' && (
                    <>
                      <Field label="Increment (%)">
                        <input type="number" min="0" max="100" step="0.5"
                          value={reviewForm.increment}
                          onChange={(e) => setReviewForm({ ...reviewForm, increment: e.target.value })} />
                      </Field>
                      <Field label="Revised designation">
                        <input value={reviewForm.designation}
                          onChange={(e) => setReviewForm({ ...reviewForm, designation: e.target.value })} />
                      </Field>
                      <Field label="Effective date">
                        <input type="date" value={reviewForm.effective_date}
                          onChange={(e) => setReviewForm({ ...reviewForm, effective_date: e.target.value })} />
                      </Field>
                    </>
                  )}
                  <Field label="Summary" full>
                    <textarea rows="5" value={reviewForm.summary}
                      onChange={(e) => setReviewForm({ ...reviewForm, summary: e.target.value })} />
                  </Field>
                </div>
              </>
            )}
          </>
        )}
      </Modal>
    </>
  )
}
