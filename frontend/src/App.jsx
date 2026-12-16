import { useEffect, useState } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import Layout from './components/Layout'
import { ProtectedRoute } from './components/ProtectedRoute'
import { ApiWarningProvider } from './context/ApiWarningProvider'
import { AuthProvider } from './context/AuthContext'
import { useApi } from './hooks/useApi'
import LoginPage from './pages/LoginPage'
import ResetPasswordPage from './pages/ResetPasswordPage'
import ParentSharePage from './pages/ParentSharePage'
import AdminDashboard from './pages/admin/AdminDashboard'
import StudentsPage from './pages/admin/StudentsPage'
import StudentProfilePage from './pages/admin/StudentProfilePage'
import TrainersPage from './pages/admin/TrainersPage'
import TrainerDetailPage from './pages/admin/TrainerDetailPage'
import ClientsPage from './pages/admin/ClientsPage'
import ClientDetailPage from './pages/admin/ClientDetailPage'
import CoursesPage from './pages/admin/CoursesPage'
import LanguagesPage from './pages/admin/LanguagesPage'
import CourseMaterialsPage from './pages/admin/CourseMaterialsPage'
import DemoClassesPage from './pages/admin/DemoClassesPage'
import EnrollmentsPage from './pages/admin/EnrollmentsPage'
import SchedulePage from './pages/admin/SchedulePage'
import BatchesPage from './pages/admin/BatchesPage'
import BatchDetailPage from './pages/admin/BatchDetailPage'
import AttendanceRequestsPage from './pages/admin/AttendanceRequestsPage'
import PayoutsPage from './pages/admin/PayoutsPage'
import ReportsPage from './pages/admin/ReportsPage'
import ActivityLogPage from './pages/admin/ActivityLogPage'
import AdminProfilePage from './pages/admin/ProfilePage'
import TrainerDashboard from './pages/trainer/TrainerDashboard'
import MyStudentsPage from './pages/trainer/MyStudentsPage'
import TrainerDemoClassesPage from './pages/trainer/DemoClassesPage'
import MarkAttendancePage from './pages/trainer/MarkAttendancePage'
import MyEarningsPage from './pages/trainer/MyEarningsPage'
import TrainerCourseMaterialsPage from './pages/trainer/CourseMaterialsPage'
import TrainerStudentProfilePage from './pages/trainer/StudentProfilePage'
import TrainerBatchesPage from './pages/trainer/BatchesPage'
import TrainerProfilePage from './pages/trainer/ProfilePage'
import ClientDashboard from './pages/client/ClientDashboard'
import ClientStudentsPage from './pages/client/ClientStudentsPage'
import ClientStudentProfilePage from './pages/client/StudentProfilePage'
import ClientDemoClassesPage from './pages/client/DemoClassesPage'
import ClientEnrollmentsPage from './pages/client/ClientEnrollmentsPage'
import ClientInvoicesPage from './pages/client/ClientInvoicesPage'
import ClientProfilePage from './pages/client/ClientProfilePage'

const ADMIN_NAV = [
  { to: '/admin', label: 'Dashboard', end: true, icon: 'grid' },
  { to: '/admin/students', label: 'Students', icon: 'users' },
  { to: '/admin/trainers', label: 'Trainers', icon: 'user-check' },
  { to: '/admin/clients', label: 'Clients', icon: 'briefcase' },
  { to: '/admin/courses', label: 'Courses', icon: 'book' },
  { to: '/admin/languages', label: 'Languages', icon: 'globe' },
  { to: '/admin/demo-classes', label: 'Demo Classes', icon: 'video' },
  { to: '/admin/enrollments', label: 'Enrollments', icon: 'clipboard-list' },
  { to: '/admin/schedule', label: 'Schedule', icon: 'calendar' },
  { to: '/admin/batches', label: 'Batches', icon: 'layers' },
  { to: '/admin/attendance-requests', label: 'Attendance Requests', icon: 'inbox' },
  { to: '/admin/payouts', label: 'Payouts', icon: 'credit-card' },
  { to: '/admin/course-materials', label: 'Course Materials', icon: 'folder' },
  { to: '/admin/reports', label: 'Reports', icon: 'bar-chart' },
  { to: '/admin/activity-log', label: 'Activity Log', icon: 'activity' },
  { to: '/admin/profile', label: 'Profile', icon: 'user-circle' },
]

const TRAINER_NAV = [
  { to: '/trainer', label: 'Dashboard', end: true, icon: 'grid' },
  { to: '/trainer/my-students', label: 'My Students', icon: 'users' },
  { to: '/trainer/demo-classes', label: 'Demo Classes', icon: 'video' },
  { to: '/trainer/mark-attendance', label: 'Mark Attendance', icon: 'check-square' },
  { to: '/trainer/my-batches', label: 'My Batches', icon: 'layers' },
  { to: '/trainer/my-earnings', label: 'My Earnings', icon: 'wallet' },
  { to: '/trainer/course-materials', label: 'Course Materials', icon: 'folder' },
  { to: '/trainer/profile', label: 'Profile', icon: 'user-circle' },
]

const CLIENT_NAV = [
  { to: '/client', label: 'Dashboard', end: true, icon: 'grid' },
  { to: '/client/students', label: 'My Students', icon: 'users' },
  { to: '/client/demo-classes', label: 'Demo Classes', icon: 'video' },
  { to: '/client/enrollments', label: 'Enrollments', icon: 'clipboard-list' },
  { to: '/client/invoices', label: 'Invoices', icon: 'receipt' },
  { to: '/client/profile', label: 'Profile', icon: 'user-circle' },
]

function TrainerShell() {
  const api = useApi()
  const [hasBatches, setHasBatches] = useState(true)
  const [hasDemoClasses, setHasDemoClasses] = useState(true)

  useEffect(() => {
    let cancelled = false
    api('/api/my-batches/')
      .then((batches) => {
        if (!cancelled) setHasBatches(batches.length > 0)
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [api])

  useEffect(() => {
    let cancelled = false
    api('/api/demo-classes/')
      .then((demoClasses) => {
        if (!cancelled) setHasDemoClasses(demoClasses.length > 0)
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [api])

  const navItems = TRAINER_NAV.filter((item) => {
    if (item.to === '/trainer/my-batches') return hasBatches
    if (item.to === '/trainer/demo-classes') return hasDemoClasses
    return true
  })

  return <Layout title="Trainer" navItems={navItems} />
}

function ClientShell() {
  const api = useApi()
  const [hasDemoClasses, setHasDemoClasses] = useState(true)

  useEffect(() => {
    let cancelled = false
    api('/api/my-client-demo-classes/')
      .then((demoClasses) => {
        if (!cancelled) setHasDemoClasses(demoClasses.length > 0)
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [api])

  const navItems = CLIENT_NAV.filter((item) => {
    if (item.to === '/client/demo-classes') return hasDemoClasses
    return true
  })

  return <Layout title="Client" navItems={navItems} />
}

export default function App() {
  return (
    <ApiWarningProvider>
      <AuthProvider>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/reset-password/:uid/:token" element={<ResetPasswordPage />} />
          <Route path="/parent/:token" element={<ParentSharePage />} />

          <Route
            path="/admin"
            element={
              <ProtectedRoute role="admin">
                <Layout title="Admin" navItems={ADMIN_NAV} />
              </ProtectedRoute>
            }
          >
            <Route index element={<AdminDashboard />} />
            <Route path="students" element={<StudentsPage />} />
            <Route path="students/:id" element={<StudentProfilePage />} />
            <Route path="trainers" element={<TrainersPage />} />
            <Route path="trainers/:id" element={<TrainerDetailPage />} />
            <Route path="clients" element={<ClientsPage />} />
            <Route path="clients/:id" element={<ClientDetailPage />} />
            <Route path="courses" element={<CoursesPage />} />
            <Route path="languages" element={<LanguagesPage />} />
            <Route path="course-materials" element={<CourseMaterialsPage />} />
            <Route path="demo-classes" element={<DemoClassesPage />} />
            <Route path="enrollments" element={<EnrollmentsPage />} />
            <Route path="schedule" element={<SchedulePage />} />
            <Route path="batches" element={<BatchesPage />} />
            <Route path="batches/:id" element={<BatchDetailPage />} />
            <Route path="attendance-requests" element={<AttendanceRequestsPage />} />
            <Route path="payouts" element={<PayoutsPage />} />
            <Route path="reports" element={<ReportsPage />} />
            <Route path="activity-log" element={<ActivityLogPage />} />
            <Route path="profile" element={<AdminProfilePage />} />
          </Route>

          <Route
            path="/trainer"
            element={
              <ProtectedRoute role="trainer">
                <TrainerShell />
              </ProtectedRoute>
            }
          >
            <Route index element={<TrainerDashboard />} />
            <Route path="my-students" element={<MyStudentsPage />} />
            <Route path="students/:id" element={<TrainerStudentProfilePage />} />
            <Route path="demo-classes" element={<TrainerDemoClassesPage />} />
            <Route path="mark-attendance" element={<MarkAttendancePage />} />
            <Route path="my-batches" element={<TrainerBatchesPage />} />
            <Route path="my-earnings" element={<MyEarningsPage />} />
            <Route path="course-materials" element={<TrainerCourseMaterialsPage />} />
            <Route path="profile" element={<TrainerProfilePage />} />
          </Route>

          <Route
            path="/client"
            element={
              <ProtectedRoute role="client">
                <ClientShell />
              </ProtectedRoute>
            }
          >
            <Route index element={<ClientDashboard />} />
            <Route path="students" element={<ClientStudentsPage />} />
            <Route path="students/:id" element={<ClientStudentProfilePage />} />
            <Route path="demo-classes" element={<ClientDemoClassesPage />} />
            <Route path="enrollments" element={<ClientEnrollmentsPage />} />
            <Route path="invoices" element={<ClientInvoicesPage />} />
            <Route path="profile" element={<ClientProfilePage />} />
          </Route>

          <Route path="/" element={<Navigate to="/login" replace />} />
          <Route path="*" element={<Navigate to="/login" replace />} />
        </Routes>
      </AuthProvider>
    </ApiWarningProvider>
  )
}
