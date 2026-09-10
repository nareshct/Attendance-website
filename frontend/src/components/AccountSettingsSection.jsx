import { useEffect, useState } from 'react'
import { useApi } from '../hooks/useApi'
import { useAuth } from '../hooks/useAuth'
import { Alert } from './Alert'
import { Button } from './Button'
import { Modal } from './Modal'

// Self-contained (fetches its own /api/auth/me/ for the recovery email) so it
// can be dropped into any role's Profile page without that page needing to
// know or pass through its own differently-shaped profile object.
export function AccountSettingsSection() {
  const api = useApi()
  const { updateToken } = useAuth()

  const [email, setEmail] = useState('')
  const [emailError, setEmailError] = useState('')
  const [emailSuccess, setEmailSuccess] = useState(false)
  const [savingEmail, setSavingEmail] = useState(false)
  const [showEmailModal, setShowEmailModal] = useState(false)

  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [pwError, setPwError] = useState('')
  const [pwSuccess, setPwSuccess] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [showPasswordModal, setShowPasswordModal] = useState(false)

  useEffect(() => {
    let cancelled = false
    api('/api/auth/me/')
      .then((data) => {
        if (!cancelled) setEmail(data.email)
      })
      .catch((err) => {
        if (!cancelled) setEmailError(err.message)
      })
    return () => {
      cancelled = true
    }
  }, [api])

  function closeEmailModal() {
    setShowEmailModal(false)
    setEmailError('')
    setEmailSuccess(false)
  }

  function closePasswordModal() {
    setShowPasswordModal(false)
    setCurrentPassword('')
    setNewPassword('')
    setConfirmPassword('')
    setPwError('')
    setPwSuccess(false)
  }

  async function handleSaveEmail(e) {
    e.preventDefault()
    setEmailError('')
    setEmailSuccess(false)
    setSavingEmail(true)
    try {
      const result = await api('/api/auth/update-email/', { method: 'POST', body: { email } })
      setEmail(result.email)
      setEmailSuccess(true)
    } catch (err) {
      setEmailError(err.message)
    } finally {
      setSavingEmail(false)
    }
  }

  async function handleChangePassword(e) {
    e.preventDefault()
    setPwError('')
    setPwSuccess(false)

    if (newPassword !== confirmPassword) {
      setPwError('New password and confirmation do not match.')
      return
    }

    setSubmitting(true)
    try {
      const result = await api('/api/auth/change-password/', {
        method: 'POST',
        body: { current_password: currentPassword, new_password: newPassword },
      })
      updateToken(result.token)
      setCurrentPassword('')
      setNewPassword('')
      setConfirmPassword('')
      setPwSuccess(true)
    } catch (err) {
      setPwError(err.message)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="flex flex-wrap gap-3">
      <Button variant="secondary" onClick={() => setShowEmailModal(true)}>Update email</Button>
      <Button variant="secondary" onClick={() => setShowPasswordModal(true)}>Change password</Button>

      <Modal open={showEmailModal} onClose={closeEmailModal} title="Recovery email">
        <p className="text-xs text-gray-500 mb-4">
          Used for "Forgot password?" — set this now so you're never locked out later.
        </p>
        <form onSubmit={handleSaveEmail} className="space-y-3">
          <input
            required
            type="email"
            autoComplete="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            className="input"
          />
          <Alert>{emailError}</Alert>
          {emailSuccess && <p className="text-sm text-brand-green">Email saved.</p>}
          <Button disabled={savingEmail} type="submit" variant="success" className="w-full">
            {savingEmail ? 'Saving…' : 'Save email'}
          </Button>
        </form>
      </Modal>

      <Modal open={showPasswordModal} onClose={closePasswordModal} title="Change password">
        <form onSubmit={handleChangePassword} className="space-y-4">
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-1">Current password</label>
            <input
              required
              type="password"
              autoComplete="current-password"
              value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)}
              className="input"
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-1">New password</label>
            <input
              required
              type="password"
              autoComplete="new-password"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              className="input"
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-1">Confirm new password</label>
            <input
              required
              type="password"
              autoComplete="new-password"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              className="input"
            />
          </div>

          <Alert>{pwError}</Alert>
          {pwSuccess && <p className="text-sm text-brand-green">Password changed successfully.</p>}

          <Button disabled={submitting} type="submit" className="w-full">
            {submitting ? 'Saving…' : 'Change password'}
          </Button>
        </form>
      </Modal>
    </div>
  )
}
