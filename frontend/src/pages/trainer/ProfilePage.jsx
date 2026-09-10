import { useEffect, useState } from 'react'
import { AccountSettingsSection } from '../../components/AccountSettingsSection'
import { Alert } from '../../components/Alert'
import { Card } from '../../components/Card'
import { useApi } from '../../hooks/useApi'

export default function TrainerProfilePage() {
  const api = useApi()
  const [profile, setProfile] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let cancelled = false
    api('/api/my-trainer-profile/')
      .then((data) => {
        if (!cancelled) setProfile(data)
      })
      .catch((err) => {
        if (!cancelled) setError(err.message)
      })
    return () => {
      cancelled = true
    }
  }, [api])

  if (error) return <Alert>{error}</Alert>
  if (!profile) return <p className="text-text-tertiary text-sm">Loading…</p>

  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-3 mb-6">
        <h1 className="text-2xl font-semibold text-navy">{profile.name}</h1>
        <AccountSettingsSection />
      </div>

      <Card className="mb-6">
        <dl className="grid grid-cols-2 sm:grid-cols-3 gap-4 text-sm">
          <div><dt className="text-text-secondary">Phone</dt><dd>{profile.phone_number}</dd></div>
          <div><dt className="text-text-secondary">Place</dt><dd>{profile.place}</dd></div>
          <div><dt className="text-text-secondary">Email</dt><dd>{profile.email || '—'}</dd></div>
          <div>
            <dt className="text-text-secondary">Default rate per class</dt>
            <dd>{profile.default_rate_per_class != null ? `₹${profile.default_rate_per_class}` : '—'}</dd>
          </div>
          <div><dt className="text-text-secondary">Active students</dt><dd>{profile.active_student_count}</dd></div>
          <div><dt className="text-text-secondary">Payout pending</dt><dd>₹{profile.payout_pending}</dd></div>
        </dl>

        {profile.course_rates.length > 0 && (
          <div className="mt-4 pt-4 border-t border-gray-100">
            <div className="text-xs text-text-secondary mb-2">Course-specific rates</div>
            <ul className="space-y-1 text-sm">
              {profile.course_rates.map((r) => (
                <li key={r.id}>{r.course_name} <span className="text-text-secondary">· ₹{r.rate_per_class}</span></li>
              ))}
            </ul>
          </div>
        )}

        {profile.enrollment_rate_overrides.length > 0 && (
          <div className="mt-4 pt-4 border-t border-gray-100">
            <div className="text-xs text-text-secondary mb-2">Enrollment-specific rates</div>
            <ul className="space-y-1 text-sm">
              {profile.enrollment_rate_overrides.map((o) => (
                <li key={o.enrollment}>
                  {o.student_name} — {o.course_name} (Batch {o.batch_number}) <span className="text-text-secondary">· ₹{o.rate_per_class}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </Card>
    </div>
  )
}
