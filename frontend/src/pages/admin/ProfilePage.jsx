import { useEffect, useState } from 'react'
import { AccountSettingsSection } from '../../components/AccountSettingsSection'
import { Alert } from '../../components/Alert'
import { Button } from '../../components/Button'
import { Card } from '../../components/Card'
import { Modal } from '../../components/Modal'
import { useApi } from '../../hooks/useApi'

export default function AdminProfilePage() {
  const api = useApi()
  const [profile, setProfile] = useState(null)
  const [error, setError] = useState('')

  const [showNameModal, setShowNameModal] = useState(false)
  const [name, setName] = useState('')
  const [nameError, setNameError] = useState('')
  const [savingName, setSavingName] = useState(false)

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

  function openNameModal() {
    setName(profile.name)
    setNameError('')
    setShowNameModal(true)
  }

  async function handleSaveName(e) {
    e.preventDefault()
    setNameError('')
    setSavingName(true)
    try {
      const result = await api('/api/auth/update-name/', { method: 'POST', body: { name } })
      setProfile((p) => ({ ...p, name: result.name }))
      setShowNameModal(false)
    } catch (err) {
      setNameError(err.message)
    } finally {
      setSavingName(false)
    }
  }

  if (error) return <Alert>{error}</Alert>
  if (!profile) return <p className="text-text-tertiary text-sm">Loading…</p>

  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-3 mb-6">
        <div className="flex items-center gap-3">
          <h1 className="text-2xl font-semibold text-navy">{profile.name}</h1>
          <button
            type="button"
            onClick={openNameModal}
            className="text-xs font-medium text-primary hover:underline focus-ring"
          >
            Edit
          </button>
        </div>
        <AccountSettingsSection />
      </div>

      <Card className="mb-6">
        <dl className="grid grid-cols-2 sm:grid-cols-3 gap-4 text-sm">
          <div><dt className="text-text-secondary">Username</dt><dd>{profile.username}</dd></div>
          <div><dt className="text-text-secondary">Role</dt><dd className="capitalize">{profile.role}</dd></div>
        </dl>
      </Card>

      <Modal open={showNameModal} onClose={() => setShowNameModal(false)} title="Update name">
        <form onSubmit={handleSaveName} className="space-y-3">
          <input
            required
            autoFocus
            value={name}
            onChange={(e) => setName(e.target.value)}
            className="input"
          />
          <Alert>{nameError}</Alert>
          <Button disabled={savingName} type="submit" variant="success" className="w-full">
            {savingName ? 'Saving…' : 'Save name'}
          </Button>
        </form>
      </Modal>
    </div>
  )
}
