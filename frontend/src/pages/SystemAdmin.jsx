import { useCallback, useEffect, useRef, useState } from 'react'
import { Database, Download, HardDrive, Lock, RefreshCw, RotateCcw, Server, Trash2, Upload, Cpu } from 'lucide-react'
import api, { errorMessage } from '../api'
import { Badge, Card, DataTable, Field, Modal, Notice, PageHead, SearchableSelect, Stat } from '../components/ui'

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
  const [software, setSoftware] = useState(null)
  const [softwareLoading, setSoftwareLoading] = useState(true)
  const [tls, setTls] = useState(null)
  const [tlsLoading, setTlsLoading] = useState(true)
  const [tlsForm, setTlsForm] = useState({ domain: '', email: '', staging: false, challenge: 'dns' })
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [confirmRestart, setConfirmRestart] = useState(null)
  const [confirmRestore, setConfirmRestore] = useState(null)
  const [confirmLocalRestore, setConfirmLocalRestore] = useState(null)
  const [confirmUpdate, setConfirmUpdate] = useState(null)
  const fileRestoreRef = useRef(null)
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

  const loadSoftware = useCallback(async (refresh = false) => {
    setSoftwareLoading(true)
    try {
      const r = await api.get(`/system/software${refresh ? '?refresh=true' : ''}`)
      setSoftware(r.data)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setSoftwareLoading(false)
    }
  }, [])

  const loadTls = useCallback(async () => {
    setTlsLoading(true)
    try {
      const r = await api.get('/system/tls')
      setTls(r.data)
      setTlsForm((f) => ({
        domain: f.domain || r.data.domain || '',
        email: f.email || r.data.email || '',
        staging: f.domain ? f.staging : Boolean(r.data.staging),
        challenge: f.challenge || 'dns',
      }))
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setTlsLoading(false)
    }
  }, [])

  const requestTls = async () => {
    setBusy('tls-request'); setError(''); setNotice('')
    try {
      const r = await api.post('/system/tls/request', tlsForm)
      setTls(r.data)
      if (tlsForm.challenge === 'dns') {
        setNotice('DNS-01 request started. Waiting for the Let’s Encrypt TXT challenge…')
      } else {
        setNotice(`HTTPS certificate installed for ${r.data.domain}${r.data.staging ? ' (staging)' : ''}. Open ${r.data.https_url}`)
      }
    } catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }

  const renewTls = async () => {
    setBusy('tls-renew'); setError(''); setNotice('')
    try {
      const r = await api.post('/system/tls/renew')
      setTls(r.data)
      if (r.data?.pending?.status === 'renewing') setNotice('Certificate renewal started automatically using TLS-ALPN-01…')
      else if (r.data?.pending?.status === 'waiting_dns') setNotice('DNS renewal started — add the new TXT record shown below.')
      else setNotice('Certificate renewal completed')
    } catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }

  const continueDns = async () => {
    setBusy('tls-dns-continue'); setError(''); setNotice('')
    try {
      const r = await api.post('/system/tls/dns/continue')
      setTls(r.data)
      setNotice('DNS TXT record submitted — waiting for Let’s Encrypt validation…')
    } catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }

  const cancelDns = async () => {
    setBusy('tls-dns-cancel'); setError(''); setNotice('')
    try {
      const r = await api.post('/system/tls/dns/cancel')
      setTls(r.data)
      setNotice('DNS validation cancelled')
    } catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }

  useEffect(() => {
    const status = tls?.pending?.status
    if (!status || !['starting', 'waiting_dns', 'verifying', 'renewing'].includes(status)) return undefined
    const timer = setInterval(() => { loadTls() }, 2500)
    return () => clearInterval(timer)
  }, [tls?.pending?.status, loadTls])

  useEffect(() => {
    load()
    loadSoftware()
    loadTls()
    return () => { if (pollRef.current) clearTimeout(pollRef.current) }
  }, [load, loadSoftware, loadTls])

  const takeBackup = async () => {
    setBusy('backup'); setError(''); setNotice('')
    try {
      const r = await api.post('/system/backups')
      setNotice(`Backup created: ${r.data.filename} (${mb(r.data.size_bytes)}) · includes uploaded documents & PDFs`)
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

  const reloadAfterRestore = (data) => {
    setNotice(`Restored ${data.restored}${data.documents_restored ? ` (${data.documents_restored} document files)` : ''}. Safety backup: ${data.safety_backup}. Backend is restarting…`)
    let tries = 0
    const poll = async () => {
      tries += 1
      try {
        const res = await fetch('/api/health', { cache: 'no-store' })
        if (res.ok) {
          window.location.reload()
          return
        }
      } catch { /* backend still restarting */ }
      if (tries < 30) pollRef.current = setTimeout(poll, 1000)
      else {
        setBusy('')
        setError('Restore completed, but the backend did not respond in time. Refresh the page manually.')
      }
    }
    pollRef.current = setTimeout(poll, 1500)
  }

  const restoreBackup = async (row) => {
    setConfirmRestore(null)
    setBusy(`restore:${row.filename}`); setError(''); setNotice('')
    try {
      const r = await api.post(`/system/backups/${encodeURIComponent(row.filename)}/restore`)
      reloadAfterRestore(r.data)
    } catch (err) { setError(errorMessage(err)); setBusy('') }
  }

  const chooseLocalRestore = (event) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (file) setConfirmLocalRestore(file)
  }

  const restoreLocalBackup = async (file) => {
    setConfirmLocalRestore(null)
    setBusy(`restore-upload:${file.name}`); setError(''); setNotice('')
    try {
      const form = new FormData()
      form.append('file', file, file.name)
      const r = await api.post('/system/backups/restore-upload', form)
      reloadAfterRestore(r.data)
    } catch (err) { setError(errorMessage(err)); setBusy('') }
  }

  const applySoftwareUpdate = async (version) => {
    setConfirmUpdate(null)
    setBusy(`software-apply:${version}`); setError(''); setNotice('')
    try {
      const r = await api.post('/system/software/apply', { version })
      setNotice(r.data.message || `Update to ${version} started; backend restarting…`)
      let tries = 0
      const poll = async () => {
        tries += 1
        try {
          const res = await api.get('/system/software')
          if (res.data?.current?.version === version) {
            window.location.reload()
            return
          }
        } catch { /* backend restarting */ }
        if (tries < 45) pollRef.current = setTimeout(poll, 2000)
        else {
          setBusy('')
          setError('The update was started, but the backend did not report the new version in time. Refresh the page to check.')
        }
      }
      pollRef.current = setTimeout(poll, 3000)
    } catch (err) { setError(errorMessage(err)); setBusy('') }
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
  const tlsPendingActive = Boolean(
    tls?.pending && ['starting', 'waiting_dns', 'verifying', 'renewing'].includes(tls.pending.status),
  )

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

      <Card title="Software management" subtitle="Check GitHub releases and apply container updates"
        style={{ marginBottom: 16 }}
        actions={<div className="row-actions">
          <button className="btn btn-outline btn-sm" onClick={() => loadSoftware(true)} disabled={softwareLoading || !!busy}>
            <RefreshCw size={14} /> {softwareLoading ? 'Checking…' : 'Check for updates'}
          </button>
          {software?.update_available && software.latest?.version && (
            <button className="btn btn-primary btn-sm" disabled={!!busy || !software.docker?.apply_supported}
              onClick={() => setConfirmUpdate(software.latest.version)}>
              <RotateCcw size={14} /> Apply {software.latest.version}
            </button>
          )}
        </div>}>
        {!software && <div className="sub">Checking for updates…</div>}
        {software && <>
          <div className="kv-grid">
            <div><span>Current version</span><strong>{software.current.version}</strong></div>
            <div><span>Build commit</span><strong>{(software.current.commit || '—').slice(0, 12)}</strong></div>
            <div><span>Container image</span><strong>{software.current.image || '—'}</strong></div>
            <div><span>Latest GitHub release</span><strong>{software.latest?.version || 'None'}</strong></div>
            <div><span>Update status</span><strong>{software.message}</strong></div>
            <div><span>One-click updates</span><strong>{software.docker?.apply_supported ? 'Ready' : 'Unavailable'}</strong></div>
          </div>
          {software.state === 'check_error' && <Notice type="error">{software.message}</Notice>}
          {software.update_available && software.latest && <>
            <Notice type="info">
              <strong>{software.latest.version}</strong> is available
              {software.latest.published_at ? ` (published ${software.latest.published_at.slice(0, 10)})` : ''}.
              {software.latest.html_url && <> <a href={software.latest.html_url} target="_blank" rel="noreferrer">View release</a></>}
            </Notice>
            {software.latest.notes && <div style={{ marginTop: 8 }}>
              <div className="sub">Release notes</div>
              <div style={{ whiteSpace: 'pre-wrap', fontSize: 12, maxHeight: 140, overflowY: 'auto' }}>{software.latest.notes}</div>
            </div>}
          </>}
          {software.state === 'no_release' && <Notice type="info">{software.message}</Notice>}
          {software.docker && !software.docker.apply_supported && (
            <Notice type="info">
              {software.docker.reason} Mount <code>/var/run/docker.sock</code> into the container and set
              <code> SELF_UPDATE_ENABLED=true</code> to enable one-click updates.
            </Notice>
          )}
          {software.checked_at && <div className="sub" style={{ marginTop: 8 }}>Last checked: {software.checked_at.replace('T', ' ')}</div>}
        </>}
      </Card>

      <Card title="Database & backups" subtitle={`Automatic daily backup at 00:00 · retain ${stats?.database?.backup_retention_days ?? 7} days · consistent online backups of the database, uploaded documents and PDFs`}
        actions={<div className="row-actions">
          <button className="btn btn-outline btn-sm" onClick={() => fileRestoreRef.current?.click()} disabled={!!busy}>
            <Upload size={14} /> Restore from file
          </button>
          <button className="btn btn-primary btn-sm" onClick={takeBackup} disabled={busy === 'backup'}>
            <Database size={14} /> {busy === 'backup' ? 'Creating…' : 'Take backup'}
          </button>
        </div>}>
        <input ref={fileRestoreRef} type="file" accept=".zip,.db,.sqlite,.sqlite3,.bak" style={{ display: 'none' }} onChange={chooseLocalRestore} />
        {db && <div className="kv-grid" style={{ marginBottom: 14 }}>
          <div><span>Engine</span><strong>SQLite {stats.sqlite_version}</strong></div>
          <div><span>Database file</span><strong>{db.path}</strong></div>
          <div><span>WAL size</span><strong>{mb(db.wal_bytes)}</strong></div>
          <div><span>Employees</span><strong>{db.table_counts.employees ?? '—'}</strong></div>
          <div><span>Punch logs</span><strong>{db.table_counts.punch_logs ?? '—'}</strong></div>
          <div><span>Salary slips</span><strong>{db.table_counts.payslips ?? '—'}</strong></div>
          <div><span>Host uptime</span><strong>{duration(stats.host_uptime_seconds)}</strong></div>
          <div><span>Scheduler</span><strong>{stats.scheduler?.running ? 'Running' : 'Stopped'}</strong></div>
          <div><span>Auto backup</span><strong>{db.backup_schedule || 'Daily at 00:00'}</strong></div>
          <div><span>Backup retention</span><strong>{db.backup_retention_days ?? 7} days</strong></div>
        </div>}
        <DataTable rows={backups} emptyText="No backups yet — click Take backup to create one" columns={[
          { label: 'Backup file', render: (r) => <span className="strong">{r.filename}</span> },
          { label: 'Size', render: (r) => mb(r.size_bytes) },
          { label: 'Created', render: (r) => r.created_at?.replace('T', ' ') },
          { label: 'Actions', className: 'text-right', render: (r) => <div className="row-actions" style={{ justifyContent: 'flex-end' }}>
            <button className="btn btn-outline btn-sm" disabled={!!busy} onClick={() => setConfirmRestore(r)}><RotateCcw size={13} /> Restore</button>
            <button className="btn btn-outline btn-sm" disabled={!!busy} onClick={() => downloadBackup(r)}><Download size={13} /> Download</button>
            <button className="btn btn-outline btn-sm" disabled={!!busy} onClick={() => removeBackup(r)}><Trash2 size={13} /> Delete</button>
          </div> },
        ]} />
      </Card>

      <Card title="HTTPS certificate (Let's Encrypt)" subtitle="Request and renew a Let's Encrypt certificate and serve the app on port 443"
        style={{ marginTop: 16 }}>
        {!tls && tlsLoading && <div className="sub">Loading HTTPS status…</div>}
        {tls && <>
          <div className="kv-grid" style={{ marginBottom: 14 }}>
            <div><span>HTTPS</span><strong>{tls.enabled ? 'Enabled' : 'Not enabled'}</strong></div>
            <div><span>Domain</span><strong>{tls.domain || '—'}</strong></div>
            <div><span>Certificate</span><strong>{tls.certificate?.present ? 'Installed' : 'Not installed'}</strong></div>
            <div><span>Expires</span><strong>{tls.certificate?.not_after || '—'}{tls.certificate?.days_remaining != null ? ` (${tls.certificate.days_remaining} days)` : ''}</strong></div>
            <div><span>Issuer</span><strong>{tls.certificate?.issuer || '—'}</strong></div>
            <div><span>Ports</span><strong>HTTP {tls.http_port} · HTTPS {tls.https_port}</strong></div>
            <div><span>Auto renewal</span><strong>{tls.auto_renewal?.available ? `Scheduled · every ${tls.auto_renewal.check_interval_hours}h` : 'Unavailable'}</strong></div>
            <div><span>Renew before expiry</span><strong>{tls.auto_renewal?.renew_before_days ?? '—'} days</strong></div>
            <div><span>Last auto renewal check</span><strong>{tls.auto_renewal?.last?.updated_at ? `${tls.auto_renewal.last.updated_at.replace('T', ' ')} · ${tls.auto_renewal.last.message || tls.auto_renewal.last.status}` : 'Pending first check'}</strong></div>
          </div>
          {tls.enabled && tls.https_url && <Notice type="success">HTTPS is active: <a href={tls.https_url} target="_blank" rel="noreferrer">{tls.https_url}</a></Notice>}
          {!tls.certbot_available && <Notice type="error">certbot is not installed in this image; HTTPS requests are unavailable.</Notice>}
          <Notice type="info">
            Let's Encrypt can validate by <strong>HTTP-01</strong> (requires public port 80) or
            <strong> DNS-01</strong> (you add a TXT record at your DNS provider; works even when port 80 is blocked).
            Once a certificate is installed, <strong>automatic TLS-ALPN-01 renewal</strong> runs in the background
            before expiry (port 443 is briefly used by lego during renewal). Private IPs (192.168.x.x) cannot be issued certificates.
          </Notice>
          {tls.pending && (
            <div style={{ marginBottom: 12 }}>
              {tls.pending.status === 'starting' && (
                <Notice type="info">{tls.pending.message || 'Starting DNS-01 challenge…'}</Notice>
              )}
              {tls.pending.status === 'renewing' && (
                <Notice type="info">{tls.pending.message || 'Renewing certificate automatically using TLS-ALPN-01…'}</Notice>
              )}
              {tls.pending.status === 'waiting_dns' && (
                <>
                  <Notice type="info">
                    Add this TXT record at your DNS provider for <strong>{tls.pending.domain}</strong>,
                    wait for DNS propagation, then click <strong>Verify DNS &amp; Continue</strong>.
                  </Notice>
                  {tls.pending.record_name && tls.pending.record_value ? (
                    <div className="kv-grid" style={{ marginBottom: 10 }}>
                      <div><span>Record type</span><strong>TXT</strong></div>
                      <div><span>Record name / host</span><strong style={{ wordBreak: 'break-all' }}>{tls.pending.record_name}</strong></div>
                      <div><span>Record value</span><strong style={{ wordBreak: 'break-all' }}>{tls.pending.record_value}</strong></div>
                    </div>
                  ) : <div className="sub">Generating DNS challenge…</div>}
                  <div className="row-actions">
                    <button className="btn btn-primary btn-sm" onClick={continueDns} disabled={!!busy || !tls.pending.record_value}>
                      <RefreshCw size={14} /> Verify DNS &amp; Continue
                    </button>
                    <button className="btn btn-outline btn-sm" onClick={cancelDns} disabled={!!busy}>Cancel</button>
                  </div>
                </>
              )}
              {tls.pending.status === 'verifying' && <>
                <Notice type="info">{tls.pending.message || 'Waiting for Let’s Encrypt validation…'}</Notice>
                <div className="row-actions">
                  <button className="btn btn-outline btn-sm" onClick={cancelDns} disabled={!!busy}>Cancel</button>
                </div>
              </>}
              {tls.pending.status === 'success' && (
                <Notice type="success">{tls.pending.message || 'Certificate issued.'}</Notice>
              )}
              {tls.pending.status === 'error' && (
                <Notice type="error"><span style={{ whiteSpace: 'pre-wrap' }}>{tls.pending.message || 'Certificate request failed.'}</span></Notice>
              )}
              {tls.pending.status === 'cancelled' && (
                <Notice type="info">{tls.pending.message || 'DNS validation cancelled.'}</Notice>
              )}
            </div>
          )}
          <div className="form-grid" style={{ marginTop: 12 }}>
            <Field label="Validation method" full hint="Use DNS-01 when inbound port 80 is blocked">
              <SearchableSelect
                value={tlsForm.challenge}
                onChange={(v) => setTlsForm({ ...tlsForm, challenge: v })}
                options={[
                  { value: 'dns', label: 'DNS-01 — manual TXT record (works without port 80)' },
                  { value: 'http', label: 'HTTP-01 — requires public port 80' },
                ]}
                clearable={false}
              />
            </Field>
            <Field label="Domain name"><input value={tlsForm.domain} placeholder="app.example.com" onChange={(e) => setTlsForm({ ...tlsForm, domain: e.target.value })} /></Field>
            <Field label="Email for expiry notices"><input type="email" value={tlsForm.email} placeholder="admin@example.com" onChange={(e) => setTlsForm({ ...tlsForm, email: e.target.value })} /></Field>
            <label className="field-inline" style={{ gridColumn: '1 / -1', cursor: 'pointer' }}>
              <input type="checkbox" checked={!!tlsForm.staging} onChange={(e) => setTlsForm({ ...tlsForm, staging: e.target.checked })} />
              Use Let's Encrypt staging environment (testing only; browsers will warn)
            </label>
            <div className="row-actions" style={{ gridColumn: '1 / -1' }}>
              <button className="btn btn-primary btn-sm" onClick={requestTls} disabled={!!busy || tlsPendingActive || !tls.certbot_available || !tlsForm.domain || !tlsForm.email}>
                <Lock size={14} /> {busy === 'tls-request' ? 'Requesting…' : tls.enabled ? 'Re-issue / update certificate' : 'Request certificate'}
              </button>
              {tls.certificate?.present && !/^\d+\.\d+\.\d+\.\d+$/.test(tls.domain || '') && (
                <button className="btn btn-outline btn-sm" onClick={renewTls} disabled={!!busy || tlsPendingActive}>
                  <RefreshCw size={14} /> {busy === 'tls-renew' ? 'Renewing…' : 'Renew certificate'}
                </button>
              )}
            </div>
          </div>
        </>}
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

      <Modal open={!!confirmUpdate} onClose={() => setConfirmUpdate(null)}
        title={`Apply update ${confirmUpdate || ''}?`}
        footer={<><button className="btn btn-outline" onClick={() => setConfirmUpdate(null)}>Cancel</button>
          <button className="btn btn-primary" onClick={() => applySoftwareUpdate(confirmUpdate)} disabled={!!busy}>
            <RotateCcw size={14} /> Apply update
          </button></>}>
        <p>The app will pull <strong>{software?.latest?.image}</strong>, replace the running container (keeping the database volume) and restart the backend.</p>
        <p style={{ marginTop: 8 }}>Current version: <strong>{software?.current?.version}</strong> → <strong>{confirmUpdate}</strong>. Active requests will be interrupted briefly. Your data is preserved.</p>
      </Modal>

      <Modal open={!!confirmRestore} onClose={() => setConfirmRestore(null)}
        title={`Restore backup ${confirmRestore?.filename || ''}?`}
        footer={<><button className="btn btn-outline" onClick={() => setConfirmRestore(null)}>Cancel</button>
          <button className="btn btn-danger" onClick={() => restoreBackup(confirmRestore)} disabled={!!busy}>
            <RotateCcw size={14} /> Restore database
          </button></>}>
        <p>Restoring replaces the <strong>entire current database</strong> — employees, attendance, payroll, users and passwords — and, for <code>.zip</code> archives, uploaded documents and generated PDFs with this backup.</p>
        <p style={{ marginTop: 8 }}>A safety backup of the current database and uploaded files is created automatically first. The backend will restart, and you may need to sign in again with the credentials from the restored backup.</p>
      </Modal>

      <Modal open={!!confirmLocalRestore} onClose={() => setConfirmLocalRestore(null)}
        title={`Restore from ${confirmLocalRestore?.name || ''}?`}
        footer={<><button className="btn btn-outline" onClick={() => setConfirmLocalRestore(null)}>Cancel</button>
          <button className="btn btn-danger" onClick={() => restoreLocalBackup(confirmLocalRestore)} disabled={!!busy}>
            <Upload size={14} /> Restore database
          </button></>}>
        <p><strong>{confirmLocalRestore?.name}</strong> ({mb(confirmLocalRestore?.size || 0)}) will be uploaded and validated as an HRMS backup archive (.zip) or legacy SQLite backup before anything is replaced.</p>
        <p style={{ marginTop: 8 }}>Restoring replaces the <strong>entire current database</strong> and, for <code>.zip</code> archives, uploaded documents and generated PDFs with the selected file. A safety backup of the current database and files is created automatically first, and the backend will restart.</p>
      </Modal>
    </>
  )
}
