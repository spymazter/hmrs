import { memo, useCallback, useEffect, useRef, useState } from 'react'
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

const STATUS_LABELS = {
  present: 'Present',
  half_day: 'Half day',
  leave: 'On leave',
  absent: 'Absent',
  week_off: 'Week off',
  holiday: 'Holiday',
  not_marked: 'Not marked',
}

const ALL_SEGMENT_PATH = Object.values(SEGMENT_LINES)
  .map(([x1, y1, x2, y2]) => `M${x1} ${y1}L${x2} ${y2}`)
  .join(' ')
const DIGIT_PATHS = Object.fromEntries(
  Object.entries(SEGMENTS).map(([digit, names]) => [
    digit,
    names
      .map((name) => {
        const [x1, y1, x2, y2] = SEGMENT_LINES[name]
        return `M${x1} ${y1}L${x2} ${y2}`
      })
      .join(' '),
  ]),
)

const LedDigit = memo(function LedDigit({ digit, size }) {
  const width = Math.max(14, Math.round((size * 40) / 70))
  return (
    <svg
      className="led-digit"
      width={width}
      height={size}
      viewBox="0 0 40 70"
      aria-hidden="true"
    >
      <path d={ALL_SEGMENT_PATH} className="led-seg dim" />
      <path d={DIGIT_PATHS[digit] || ''} className="led-seg on" />
    </svg>
  )
})

const LedNumber = memo(function LedNumber({ value, size = 26, tone = 'green', label }) {
  const raw = String(Math.max(0, Number(value) || 0))
  const digits = raw.length < 2 ? raw.padStart(2, '0') : raw
  return (
    <span className={`led-number tone-${tone}`} aria-label={label || raw}>
      {digits.split('').map((digit, index) => (
        <LedDigit key={`${index}-${digit}`} digit={digit} size={size} />
      ))}
    </span>
  )
})

function personMeta(person, isAvailable) {
  const parts = [person.employee_code]
  if (!isAvailable || person.status !== 'present') {
    parts.push(STATUS_LABELS[person.status] || person.status || '')
  }
  return parts.filter(Boolean).join(' · ')
}

const RosterList = memo(function RosterList({ title, people, tone, isAvailable, note }) {
  return (
    <div className={`led-roster-panel ${tone}`}>
      <div className="led-roster-head">
        <span>{title}</span>
        <b>{people.length}</b>
      </div>
      {note && <div className="led-roster-note">{note}</div>}
      <div className="led-roster-list">
        {people.length === 0 && <div className="led-hover-empty">None</div>}
        {people.map((person) => (
          <div className="led-roster-chip" key={`${person.employee_code}-${person.status}`}>
            <span className="led-person-name">{person.employee_name}</span>
            <small>{personMeta(person, isAvailable)} · {person.department}</small>
          </div>
        ))}
      </div>
    </div>
  )
})

const HoverList = memo(function HoverList({ title, people, tone, isAvailable }) {
  return (
    <div className={`led-hover-col ${tone}`}>
      <div className={`led-hover-section ${tone}`}>{title} · {people.length}</div>
      <ul>
        {people.length === 0 && <li className="led-hover-empty">None</li>}
        {people.map((person) => (
          <li key={`${person.employee_code}-${person.status}`}>
            <span className="led-person-name">{person.employee_name}</span>
            <small>{personMeta(person, isAvailable)}</small>
          </li>
        ))}
      </ul>
    </div>
  )
})

const TotalPanel = memo(function TotalPanel({ totals, date, onHover, onLeave }) {
  const title = `Total staff available today (${totals.available} / ${totals.total})`
  return (
    <div
      className="led-total-panel led-hoverable"
      tabIndex={0}
      onMouseEnter={(event) => onHover(event, title, totals.available_staff, totals.not_available_staff)}
      onMouseLeave={onLeave}
      onFocus={(event) => onHover(event, title, totals.available_staff, totals.not_available_staff)}
      onBlur={onLeave}
    >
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
          available / total capacity · {date} · available = present or half-day
        </div>
      </div>
      <div className="led-total-side">
        <div className="led-chip"><span>On leave</span><b>{totals.on_leave}</b></div>
        <div className="led-chip"><span>Absent</span><b>{totals.absent}</b></div>
        <div className="led-chip"><span>Not marked</span><b>{totals.not_marked}</b></div>
      </div>
    </div>
  )
})

const DeptTile = memo(function DeptTile({ dept, onHover, onLeave }) {
  const title = `${dept.department} — ${dept.available} / ${dept.total} available today`
  return (
    <div
      className="led-dept led-hoverable"
      tabIndex={0}
      onMouseEnter={(event) => onHover(event, title, dept.available_staff, dept.not_available_staff)}
      onMouseLeave={onLeave}
      onFocus={(event) => onHover(event, title, dept.available_staff, dept.not_available_staff)}
      onBlur={onLeave}
    >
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
})

const HoverPanel = memo(function HoverPanel({ hover, onEnter, onLeave }) {
  return (
    <div
      className="led-hover-panel"
      role="tooltip"
      style={{ left: hover.left, top: hover.top, width: hover.panelWidth }}
      onMouseEnter={onEnter}
      onMouseLeave={onLeave}
    >
      <div className="led-hover-title">{hover.title}</div>
      <div className="led-hover-cols">
        <HoverList title="Available" people={hover.available} tone="available" isAvailable />
        <HoverList title="Not available" people={hover.notAvailable} tone="unavailable" isAvailable={false} />
      </div>
    </div>
  )
})

export default function DepartmentHeadcount() {
  const [data, setData] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [hover, setHover] = useState(null)
  const hideTimer = useRef(null)

  const load = useCallback((showBusy = true) => {
    if (showBusy) setBusy(true)
    api.get('/dashboard/department-headcount')
      .then((response) => {
        setData(response.data)
        setError('')
      })
      .catch((err) => {
        setError(err.response?.data?.detail || 'Unable to load department headcount')
      })
      .finally(() => { if (showBusy) setBusy(false) })
  }, [])

  useEffect(() => {
    load(true)
    const timer = setInterval(() => load(false), 5 * 60 * 1000)
    return () => clearInterval(timer)
  }, [load])

  useEffect(() => () => clearTimeout(hideTimer.current), [])

  const cancelHide = useCallback(() => clearTimeout(hideTimer.current), [])

  const scheduleHide = useCallback(() => {
    cancelHide()
    hideTimer.current = setTimeout(() => setHover(null), 120)
  }, [cancelHide])

  const showHover = useCallback((event, title, available, notAvailable) => {
    cancelHide()
    const rect = event.currentTarget.getBoundingClientRect()
    const panelWidth = Math.min(460, Math.max(280, window.innerWidth - 24))
    let left = Math.max(12, rect.left)
    if (left + panelWidth > window.innerWidth - 12) left = window.innerWidth - panelWidth - 12
    const panelHeight = 340
    let top = rect.bottom + 8
    if (top + panelHeight > window.innerHeight - 12) top = Math.max(12, rect.top - panelHeight - 8)
    setHover({
      title,
      available: available || [],
      notAvailable: notAvailable || [],
      left: Math.max(12, left),
      top,
      panelWidth,
    })
  }, [cancelHide])

  if (error && !data) return null

  const totals = data?.totals || {}
  return (
    <>
      <Card
        title="Staff capacity — LED headcount"
        subtitle="Department-wise staff available today · students excluded · names listed below and on tile hover"
        actions={(
          <button className="btn btn-outline btn-sm" onClick={() => load(true)} disabled={busy}>
            <RefreshCw size={14} /> Refresh
          </button>
        )}
      >
        {error && <div className="notice error" style={{ marginBottom: 12 }}>{error}</div>}
        {!data ? <div className="loader">Loading LED headcount…</div> : (
          <div className="led-board">
            <TotalPanel totals={totals} date={data.date} onHover={showHover} onLeave={scheduleHide} />
            <div className="led-dept-grid">
              {data.departments.map((dept) => (
                <DeptTile
                  key={dept.department_id ?? 'unassigned'}
                  dept={dept}
                  onHover={showHover}
                  onLeave={scheduleHide}
                />
              ))}
            </div>
            <div className="led-roster-grid">
              <RosterList
                title="Available today"
                people={totals.available_staff || []}
                tone="available"
                isAvailable
              />
              <RosterList
                title="Not available today"
                people={totals.not_available_staff || []}
                tone="unavailable"
                isAvailable={false}
                note={totals.hidden_not_available ? `${totals.hidden_not_available} unmapped employee ID(s) hidden` : ''}
              />
            </div>
          </div>
        )}
      </Card>

      {hover && <HoverPanel hover={hover} onEnter={cancelHide} onLeave={scheduleHide} />}
    </>
  )
}
