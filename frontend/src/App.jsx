import { BrowserRouter, Navigate, Outlet, Route, Routes } from 'react-router-dom'
import { useAuth } from './context/AuthContext'
import Layout from './components/Layout'
import Login from './pages/Login'
import Dashboard from './pages/Dashboard'
import Birthdays from './pages/Birthdays'
import Employees from './pages/Employees'
import EmployeeDocuments from './pages/EmployeeDocuments'
import Circulars from './pages/Circulars'
import NoticeBoard from './pages/NoticeBoard'
import MasterData from './pages/MasterData'
import Shifts from './pages/Shifts'
import ShiftGroups from './pages/ShiftGroups'
import LunchBreak from './pages/LunchBreak'
import Devices from './pages/Devices'
import Attendance from './pages/Attendance'
import AdvancedReports from './pages/AdvancedReports'
import Reports from './pages/Reports'
import Payroll from './pages/Payroll'
import Leaves from './pages/Leaves'
import Letters from './pages/Letters'
import Appraisals from './pages/Appraisals'
import AccessControl from './pages/AccessControl'
import AuditTrail from './pages/AuditTrail'
import SystemAdmin from './pages/SystemAdmin'
import AppUsage from './pages/AppUsage'
import EmailReports from './pages/EmailReports'
import MyPortal from './pages/MyPortal'

function Protected() {
  const { user, loading } = useAuth()
  if (loading) return <div className="loader" style={{ marginTop: 100 }}>Loading application…</div>
  return user ? <Outlet /> : <Navigate to="/login" replace />
}

function Guard({ perm, children }) {
  const { has } = useAuth()
  return has(...perm) ? children : <Home />
}

function Home() {
  const { has } = useAuth()
  if (has('dashboard.view', 'self.portal')) return <Dashboard />
  if (has('payroll.view', 'payroll.manage', 'payslip.view')) return <Navigate to="/payroll" replace />
  return <div className="card" style={{ padding: 24 }}>You do not have access to any modules yet. Contact an administrator.</div>
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route element={<Protected />}>
          <Route element={<Layout />}>
            <Route path="/" element={<Home />} />
            <Route path="/birthdays" element={<Guard perm={['employee.view']}><Birthdays /></Guard>} />
            <Route path="/employees" element={<Guard perm={['employee.view']}><Employees /></Guard>} />
            <Route path="/documents" element={<Guard perm={['document.view', 'self.portal']}><EmployeeDocuments /></Guard>} />
            <Route path="/circulars" element={<Guard perm={['circular.manage']}><Circulars /></Guard>} />
            <Route path="/notice-board" element={<Guard perm={['self.portal', 'dashboard.view']}><NoticeBoard /></Guard>} />
            <Route path="/departments" element={<Guard perm={['employee.view']}><MasterData type="departments" /></Guard>} />
            <Route path="/designations" element={<Guard perm={['employee.view']}><MasterData type="designations" /></Guard>} />
            <Route path="/locations" element={<Guard perm={['employee.view']}><MasterData type="locations" /></Guard>} />
            <Route path="/shifts" element={<Guard perm={['shift.view', 'employee.view']}><Shifts /></Guard>} />
            <Route path="/shift-groups" element={<Guard perm={['shift.view', 'employee.view']}><ShiftGroups /></Guard>} />
            <Route path="/lunch-break" element={<Guard perm={['shift.view', 'employee.view']}><LunchBreak /></Guard>} />
            <Route path="/leaves" element={<Guard perm={['leave.view']}><Leaves /></Guard>} />
            <Route path="/letters" element={<Guard perm={['letter.view', 'letter.manage']}><Letters /></Guard>} />
            <Route path="/appraisals" element={<Guard perm={['appraisal.self', 'appraisal.manage', 'appraisal.final']}><Appraisals /></Guard>} />
            <Route path="/attendance" element={<Guard perm={['attendance.view']}><Attendance /></Guard>} />
            <Route path="/reports" element={<Guard perm={['report.view']}><Reports /></Guard>} />
            <Route path="/advanced-reports" element={<Guard perm={['report.view']}><AdvancedReports /></Guard>} />
            <Route path="/devices" element={<Guard perm={['device.view']}><Devices /></Guard>} />
            <Route path="/payroll" element={<Guard perm={['payroll.view', 'payslip.view']}><Payroll /></Guard>} />
            <Route path="/access" element={<Guard perm={['access.view']}><AccessControl /></Guard>} />
            <Route path="/audit" element={<Guard perm={['access.manage']}><AuditTrail /></Guard>} />
            <Route path="/system" element={<Guard perm={['access.manage']}><SystemAdmin /></Guard>} />
            <Route path="/app-usage" element={<Guard perm={['access.manage']}><AppUsage /></Guard>} />
            <Route path="/email-reports" element={<Guard perm={['access.manage']}><EmailReports /></Guard>} />
            <Route path="/portal" element={<Guard perm={['self.portal']}><MyPortal /></Guard>} />
          </Route>
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  )
}
