import { useCallback, useEffect, useRef, useState } from 'react'
import { Database, Download, HardDrive, RefreshCw, Server, Trash2, Cpu } from 'lucide-react'
import api, { errorMessage } from '../api'
import { Badge, Card, DataTable, Modal, Notice, PageHead, Stat } from '../components/ui'

const mb = (bytes) => `${(bytes / 1024 / 1024).toFixed(1)} MB`
const gb = (bytes) => `${(bytes / 1024 / 1024 / 1024).toFixed(1)} GB`
const duration = (seconds) => {
  if (seconds == null) return '—'
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  return h ? `${h}h ${m}m` : `${m}m`
}

export default function SystemAdmin() {
  const [stats, setStats] = useState(null)
  const [backups, setBackups] = useState([])
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [confirmRestart, setConfirmRestart] = useState(null)
  const pollRef = useRef(null)

  const load = useCallback(async (quiet = false) => {
    try {
      const [s, b] = await Promise.all([
        api.get('/system/stats'),
        api.get('/system/backups'),
      ])
      setStats(s.data)
      setBackups(b.data)
      if (!quiet) setError('')
    } catch (err) {
      if (!quiet) setError(errorMessage(err))
    }
  }, [])

  useEffect(() => {
    load()
    return () => { if (pollRef.current) clearTimeout(pollRef.current) }
  }, [load])

  const takeBackup = async () => {
    setBusy('backup'); setError(''); setNotice('')
    try {
      const r = await api.post('/system/backups')
      setNotice(`Database backup created: ${r.data.filename} (${mb(r.data.size_bytes)})`)
      load(true)
    } catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }

  const downloadBackup = async (row) => {
    setBusy(`download:${row.filename}`); setError('')
    try {
      const response = await api.get(`/system/backups/${encodeURIComponent(row.filename)}/download`, { responseType: 'blob' })
      const url = URL.createObjectURL(new Blob([response.data], { type: 'application/octet-stream' }))
      const a = document.createElement('a')
      a.href = url; a.download = row.filename
      document.body.appendChild(a); a.click(); a.remove()
      URL.revokeObjectURL(url)
    } catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }

  const removeBackup = async (row) => {
    if (!window.confirm(`Delete backup ${row.filename}?`)) return
    setBusy(`delete:${row.filename}`); setError(''); setNotice('')
    try {
      await api.delete(`/system/backups/${encodeURIComponent(row.filename)}`)
      setNotice(`Deleted backup ${row.filename}`)
      load(true)
    } catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }

  const restart = async (service) => {
    setConfirmRestart(null)
    setBusy(`restart:${service.name}`); setError(''); setNotice('')
    try {
      await api.post(`/system/services/${encodeURIComponent(service.name)}/restart`)
      setNotice(`Restart of ${service.name} initiated…`)
      // The backend process stops briefly during restart, so poll gently.
      let tries = 0
      const poll = async () => {
        tries += 1
        try {
          await load(true)
          const svc = (await api.get('/system/stats')).data.services.find((s) => s.name === service.name)
          if (svc && svc.status === 'RUNNING' && tries > 1) {
            setNotice(`${service.name} restarted successfully (PID ${svc.pid})`)
            setBusy('')
            return
          }
        } catch { /* service still coming up */ }
        if (tries < 20) pollRef.current = setTimeout(poll, 2000)
        else {
          setBusy('')
          setError(`Timed out waiting for ${service.name} to come back; refresh to check status`)
        }
      }
      pollRef.current = setTimeout(poll, 1500)
    } catch (err) { setError(errorMessage(err)); setBusy('') }
  }

  const db = stats?.database
  const memory = stats?.memory
  const disk = stats?.disk
  const services = stats?.services || []
  const runningCount = services.filter((s) => s.status === 'RUNNING').length

  return (
    <>
      <PageHead title="System administration" subtitle="Database backups, runtime statistics and supervised service controls"
        actions={<button className="btn btn-outline" onClick={() => load()} disabled={!!busy}><RefreshCw size={14} /> Refresh</button>} />
      <Notice type="error">{error}</Notice>
      <Notice type="success">{notice}</Notice>

      <div className="grid-4" style={{ marginBottom: 16 }}>
        <Stat icon={<Cpu size={19} />} label="CPU load (1m)" value={stats ? (stats.load_avg?.[0] ?? '—') : '—'}
          foot={`${stats?.cpu_count ?? '—'} cores`} />
        <Stat icon={<Server size={19} />} label="Memory used" value={memory ? `${memory.used_percent}%` : '—'}
          foot={memory ? `${mb(memory.used_mb * 1024 * 1024)} of ${mb(memory.total_mb * 1024 * 1024)}` : ''} color="#0284c7" />
        <Stat icon={<HardDrive size={19} />} label="Disk used" value={disk ? `${disk.used_percent}%` : '—'}
          foot={disk ? `${gb(disk.used_bytes)} of ${gb(disk.total_bytes)}` : ''} color="#d97706" />
        <Stat icon={<Database size={19} />} label="Database" value={db ? mb(db.size_bytes) : '—'}
          foot={`${runningCount}/${services.length} services running`} color="#16a34a" />
      </div>

      <Card title="Database & backups" subtitle="Consistent online SQLite snapshot including WAL data"
        actions={<button className="btn btn-primary btn-sm" onClick={takeBackup} disabled={busy === 'backup'}>
          <Database size={14} /> {busy === 'backup' ? 'Creating…' : 'Take backup'}
        </button>}>
        {db && <div className="kv-grid" style={{ marginBottom: 14 }}>
          <div><span>Engine</span><strong>SQLite {stats.sqlite_version}</strong></div>
          <div><span>Database file</span><strong>{db.path}</strong></div>
          <div><span>WAL size</span><strong>{mb(db.wal_bytes)}</strong></div>
          <div><span>Employees</span><strong>{db.table_counts.employees ?? '—'}</strong></div>
          <div><span>Punch logs</span><strong>{db.table_counts.punch_logs ?? '—'}</strong></div>
          <div><span>Salary slips</span><strong>{db.table_counts.payslips ?? '—'}</strong></div>
          <div><span>Host uptime</span><strong>{duration(stats.host_uptime_seconds)}</strong></div>
          <div><span>Scheduler</span><strong>{stats.scheduler?.running ? 'Running' : 'Stopped'}</strong></div>
        </div>}
        <DataTable rows={backups} emptyText="No backups yet — click Take backup to create one" columns={[
          { label: 'Backup file', render: (r) => <span className="strong">{r.filename}</span> },
          { label: 'Size', render: (r) => mb(r.size_bytes) },
          { label: 'Created', render: (r) => r.created_at?.replace('T', ' ') },
          { label: 'Actions', className: 'text-right', render: (r) => <div className="row-actions" style={{ justifyContent: 'flex-end' }}>
            <button className="btn btn-outline btn-sm" disabled={!!busy} onClick={() => downloadBackup(r)}><Download size={13} /> Download</button>
            <button className="btn btn-outline btn-sm" disabled={!!busy} onClick={() => removeBackup(r)}><Trash2 size={13} /> Delete</button>
          </div> },
        ]} />
      </Card>

      <Card title="Running services" subtitle="Processes managed by supervisor" style={{ marginTop: 16 }}>
        <DataTable rows={services} emptyText="No supervised services detected" columns={[
          { label: 'Service', render: (r) => <span className="strong">{r.name}</span> },
          { label: 'Status', render: (r) => <Badge status={r.status === 'RUNNING' ? 'active' : 'inactive'}>{r.status}</Badge> },
          { label: 'PID', render: (r) => r.pid ?? '—' },
          { label: 'Uptime', render: (r) => r.uptime || '—' },
          { label: 'Actions', className: 'text-right', render: (r) => <button className="btn btn-outline btn-sm"
            disabled={!!busy} onClick={() => setConfirmRestart(r)}><RefreshCw size={13} /> Restart</button> },
        ]} />
      </Card>

      <Modal open={!!confirmRestart} onClose={() => setConfirmRestart(null)}
        title={`Restart ${confirmRestart?.name || ''}?`}
        footer={<><button className="btn btn-outline" onClick={() => setConfirmRestart(null)}>Cancel</button>
          <button className="btn btn-primary" onClick={() => restart(confirmRestart)}>Restart service</button></>}>
        <p>Restarting <strong>{confirmRestart?.name}</strong> will briefly interrupt the application. Any active requests may be dropped; saved data is unaffected.</p>
      </Modal>
    </>
  )
}
