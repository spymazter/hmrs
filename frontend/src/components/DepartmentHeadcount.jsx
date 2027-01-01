import { useCallback, useEffect, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import api from '../api'
import { Card } from './ui'

const SEGMENTS = {
  0: ['a', 'b', 'c', 'd', 'e', 'f'],
  1: ['b', 'c'],
  2: ['a', 'b', 'd', 'e', 'g'],
  3: ['a', 'b', 'c', 'd', 'g'],
  4: ['b', 'c', 'f', 'g'],
  5: ['a', 'c', 'd', 'f', 'g'],
  6: ['a', 'c', 'd', 'e', 'f', 'g'],
  7: ['a', 'b', 'c'],
  8: ['a', 'b', 'c', 'd', 'e', 'f', 'g'],
  9: ['a', 'b', 'c', 'd', 'f', 'g'],
}

const SEGMENT_LINES = {
  a: [10, 6, 30, 6],
  b: [34, 10, 34, 32],
  c: [34, 38, 34, 60],
  d: [10, 64, 30, 64],
  e: [6, 38, 6, 60],
  f: [6, 10, 6, 32],
  g: [10, 35, 30, 35],
}

function LedDigit({ digit, size }) {
  const active = new Set(SEGMENTS[digit] || [])
  const width = Math.max(14, Math.round((size * 40) / 70))
  return (
    <svg
      className="led-digit"
      width={width}
      height={size}
      viewBox="0 0 40 70"
      aria-hidden="true"
    >
      {Object.entries(SEGMENT_LINES).map(([name, [x1, y1, x2, y2]]) => (
        <line
          key={name}
          x1={x1}
          y1={y1}
          x2={x2}
          y2={y2}
          className={`led-seg ${active.has(name) ? 'on' : ''}`}
        />
      ))}
    </svg>
  )
}

function LedNumber({ value, size = 26, tone = 'green', label }) {
  const raw = String(Math.max(0, Number(value) || 0))
  const digits = raw.length < 2 ? raw.padStart(2, '0') : raw
  return (
    <span className={`led-number tone-${tone}`} aria-label={label || raw} title={label || raw}>
      {digits.split('').map((digit, index) => (
        <LedDigit key={`${index}-${digit}`} digit={digit} size={size} />
      ))}
    </span>
  )
}

function DeptTile({ dept }) {
  return (
    <div className="led-dept" title={`${dept.department}: ${dept.available} of ${dept.total} available today`}>
      <div className="led-dept-head">
        <span className="led-dept-name">{dept.department}</span>
        <span className="led-dept-status">{dept.capacity_percent}%</span>
      </div>
      <div className="led-dept-count">
        <LedNumber
          value={dept.available}
          size={34}
          tone="green"
          label={`${dept.available} available`}
        />
        <span className="led-dept-slash">/</span>
        <LedNumber
          value={dept.total}
          size={24}
          tone="amber"
          label={`${dept.total} total capacity`}
        />
      </div>
      <div className="led-dept-meta">
        <span>Leave {dept.on_leave}</span>
        <span>Absent {dept.absent}</span>
      </div>
      <div className="led-capacity-bar" aria-hidden="true">
        <span style={{ width: `${Math.min(100, Math.max(0, dept.capacity_percent))}%` }} />
      </div>
    </div>
  )
}

export default function DepartmentHeadcount() {
  const [data, setData] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(() => {
    setBusy(true)
    api.get('/dashboard/department-headcount')
      .then((response) => {
        setData(response.data)
        setError('')
      })
      .catch((err) => {
        setError(err.response?.data?.detail || 'Unable to load department headcount')
      })
      .finally(() => setBusy(false))
  }, [])

  useEffect(() => {
    load()
    const timer = setInterval(load, 5 * 60 * 1000)
    return () => clearInterval(timer)
  }, [load])

  if (error && !data) return null

  const totals = data?.totals || {}
  return (
    <Card
      title="Staff capacity — LED headcount"
      subtitle="Department-wise staff available today · students excluded"
      actions={(
        <button className="btn btn-outline btn-sm" onClick={load} disabled={busy}>
          <RefreshCw size={14} /> Refresh
        </button>
      )}
    >
      {error && <div className="notice error" style={{ marginBottom: 12 }}>{error}</div>}
      {!data ? <div className="loader">Loading LED headcount…</div> : (
        <div className="led-board">
          <div className="led-total-panel">
            <div>
              <div className="led-eyebrow">TOTAL STAFF AVAILABLE TODAY</div>
              <div className="led-total-row">
                <LedNumber
                  value={totals.available}
                  size={56}
                  tone="green"
                  label={`${totals.available} staff available today`}
                />
                <span className="led-total-slash">/</span>
                <LedNumber
                  value={totals.total}
                  size={38}
                  tone="amber"
                  label={`${totals.total} total staff capacity`}
                />
              </div>
              <div className="led-caption">
                available / total capacity · {data.date} · available = present or half-day
              </div>
            </div>
            <div className="led-total-side">
              <div className="led-chip"><span>On leave</span><b>{totals.on_leave}</b></div>
              <div className="led-chip"><span>Absent</span><b>{totals.absent}</b></div>
              <div className="led-chip"><span>Not marked</span><b>{totals.not_marked}</b></div>
            </div>
          </div>
          <div className="led-dept-grid">
            {data.departments.map((dept) => (
              <DeptTile key={dept.department_id ?? 'unassigned'} dept={dept} />
            ))}
          </div>
        </div>
      )}
    </Card>
  )
}
