import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Alert } from '../../components/Alert'
import { Badge } from '../../components/Badge'
import { Button } from '../../components/Button'
import { Card, StatCard } from '../../components/Card'
import { useApi } from '../../hooks/useApi'
import { formatDate } from '../../utils/date'
import { formatTime } from '../../utils/schedule'

export default function ClientDemoClassesPage() {
  const api = useApi()
  const navigate = useNavigate()
  const [tab, setTab] = useState('scheduled')
  const [demoClasses, setDemoClasses] = useState([])
  const [error, setError] = useState('')

  const loadDemoClasses = useCallback(() => {
    // The nav link to this page is already hidden for a client with zero demo
    // classes (see ClientShell in App.jsx) — this covers reaching the URL directly.
    return api('/api/my-client-demo-classes/').then((data) => {
      if (data.length === 0) {
        navigate('/client', { replace: true })
        return
      }
      setDemoClasses(data)
    })
  }, [api, navigate])

  useEffect(() => {
    loadDemoClasses().catch((err) => setError(err.message))
  }, [loadDemoClasses])

  const filtered = demoClasses.filter((d) => d.status === tab)

  const enrolledCount = demoClasses.filter((d) => d.status === 'enrolled').length
  const declinedCount = demoClasses.filter((d) => d.status === 'declined').length
  // Still-scheduled (undecided) demos don't count either way — the rate only
  // reflects demos that have actually reached an outcome so far.
  const decidedCount = enrolledCount + declinedCount
  const conversionRate = decidedCount > 0 ? Math.round((enrolledCount / decidedCount) * 100) : null

  return (
    <div>
      <h1 className="text-2xl font-semibold text-navy mb-6">Demo Classes</h1>

      <Alert className="mb-4">{error}</Alert>

      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4 mb-6">
        <StatCard label="Total demo classes" value={demoClasses.length} accentClass="text-navy" />
        <StatCard label="Enrolled" value={enrolledCount} accentClass="text-success" />
        <StatCard label="Declined" value={declinedCount} accentClass="text-error" />
        <StatCard
          label="Conversion rate"
          value={conversionRate != null ? `${conversionRate}%` : '—'}
          accentClass="text-brand-violet"
        />
      </div>

      <div className="flex gap-2 mb-4">
        {['scheduled', 'enrolled', 'declined'].map((t) => (
          <Button key={t} variant={tab === t ? 'primary' : 'secondary'} className="capitalize" onClick={() => setTab(t)}>
            {t}
          </Button>
        ))}
      </div>

      <Card className="p-0 overflow-x-auto">
        <table className="table">
          <thead className="table-head-row">
            <tr>
              <th className="table-head-cell">#</th>
              <th className="table-head-cell">Date</th>
              <th className="table-head-cell">Time</th>
              <th className="table-head-cell">Student</th>
              <th className="table-head-cell">Course</th>
              <th className="table-head-cell">Status</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map((d, i) => (
              <tr key={d.id} className="table-row">
                <td className="table-cell text-text-tertiary">{i + 1}</td>
                <td className="table-cell font-medium">{formatDate(d.date)}</td>
                <td className="table-cell">{formatTime(d.time)}</td>
                <td className="table-cell">
                  <Link to={`/client/students/${d.student}`} className="font-medium text-primary hover:underline focus-ring">
                    {d.student_name}
                  </Link>
                </td>
                <td className="table-cell">{d.course_name}</td>
                <td className="table-cell"><Badge status={d.status} /></td>
              </tr>
            ))}
            {filtered.length === 0 && (
              <tr><td colSpan={6} className="table-cell text-center text-gray-400">No demo classes here.</td></tr>
            )}
          </tbody>
        </table>
      </Card>
    </div>
  )
}
