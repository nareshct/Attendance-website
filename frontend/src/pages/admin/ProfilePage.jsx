import { useEffect, useState } from 'react'
import { AccountSettingsSection } from '../../components/AccountSettingsSection'
import { Alert } from '../../components/Alert'
import { Card } from '../../components/Card'
import { useApi } from '../../hooks/useApi'

export default function AdminProfilePage() {
  const api = useApi()
  const [profile, setProfile] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let cancelled = false
    api('/api/auth/me/')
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
        <h1 className="text-2xl font-semibold text-navy">{profile.username}</h1>
        <AccountSettingsSection />
      </div>

      <Card className="mb-6">
        <dl className="grid grid-cols-2 sm:grid-cols-3 gap-4 text-sm">
          <div><dt className="text-text-secondary">Username</dt><dd>{profile.username}</dd></div>
          <div><dt className="text-text-secondary">Role</dt><dd className="capitalize">{profile.role}</dd></div>
        </dl>
      </Card>
    </div>
  )
}
