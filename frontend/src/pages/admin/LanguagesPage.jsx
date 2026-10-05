import { useCallback, useEffect, useState } from 'react'
import { Alert } from '../../components/Alert'
import { Button } from '../../components/Button'
import { Card } from '../../components/Card'
import { Modal } from '../../components/Modal'
import { useApi } from '../../hooks/useApi'

const EMPTY_FORM = { name: '' }

export default function LanguagesPage() {
  const api = useApi()
  const [languages, setLanguages] = useState([])
  const [showForm, setShowForm] = useState(false)
  const [form, setForm] = useState(EMPTY_FORM)
  const [error, setError] = useState('')
  // Separate from `error` (page banner: list-load failures) so the "Add language" form's
  // own error doesn't also render behind the modal in that banner.
  const [formError, setFormError] = useState('')
  const [submitting, setSubmitting] = useState(false)

  const [editingLanguageId, setEditingLanguageId] = useState(null)
  const [editForm, setEditForm] = useState(EMPTY_FORM)
  const [editError, setEditError] = useState('')
  const [savingEdit, setSavingEdit] = useState(false)

  const loadLanguages = useCallback(async () => {
    setLanguages(await api('/api/languages/'))
  }, [api])

  useEffect(() => {
    loadLanguages().catch((err) => setError(err.message))
  }, [loadLanguages])

  async function handleSubmit(e) {
    e.preventDefault()
    setSubmitting(true)
    setFormError('')
    try {
      await api('/api/languages/', { method: 'POST', body: form })
      setForm(EMPTY_FORM)
      setShowForm(false)
      await loadLanguages()
    } catch (err) {
      setFormError(err.message)
    } finally {
      setSubmitting(false)
    }
  }

  function openEditLanguage(language) {
    setEditingLanguageId(language.id)
    setEditForm({ name: language.name })
    setEditError('')
  }

  function closeEditLanguage() {
    setEditingLanguageId(null)
    setEditForm(EMPTY_FORM)
    setEditError('')
  }

  async function handleEditSubmit(e) {
    e.preventDefault()
    setSavingEdit(true)
    setEditError('')
    try {
      await api(`/api/languages/${editingLanguageId}/`, { method: 'PATCH', body: editForm })
      closeEditLanguage()
      await loadLanguages()
    } catch (err) {
      setEditError(err.message)
    } finally {
      setSavingEdit(false)
    }
  }

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-2xl font-semibold text-navy">Languages</h1>
        <Button onClick={() => { setShowForm(true); setFormError('') }}>+ Add language</Button>
      </div>

      <Alert className="mb-4">{error}</Alert>

      <Modal open={showForm} onClose={() => { setShowForm(false); setFormError('') }} title="Add language">
        <form onSubmit={handleSubmit} className="grid grid-cols-1 gap-3">
          <input required placeholder="Language name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="input" />
          <Alert>{formError}</Alert>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={() => { setShowForm(false); setFormError('') }}>
              Cancel
            </Button>
            <Button type="submit" variant="success" disabled={submitting}>
              {submitting ? 'Saving…' : 'Save language'}
            </Button>
          </div>
        </form>
      </Modal>

      <Modal open={editingLanguageId != null} onClose={closeEditLanguage} title="Edit language">
        <form onSubmit={handleEditSubmit} className="grid grid-cols-1 gap-3">
          <input required placeholder="Language name" value={editForm.name} onChange={(e) => setEditForm({ ...editForm, name: e.target.value })} className="input" />
          <Alert>{editError}</Alert>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={closeEditLanguage}>
              Cancel
            </Button>
            <Button type="submit" variant="success" disabled={savingEdit}>
              {savingEdit ? 'Saving…' : 'Save changes'}
            </Button>
          </div>
        </form>
      </Modal>

      <Card className="p-0 overflow-x-auto">
        <table className="table">
          <thead className="table-head-row">
            <tr>
              <th className="table-head-cell">#</th>
              <th className="table-head-cell">Language</th>
              <th className="table-head-cell">Actions</th>
            </tr>
          </thead>
          <tbody>
            {languages.map((l, i) => (
              <tr key={l.id} className="table-row">
                <td className="table-cell text-text-tertiary">{i + 1}</td>
                <td className="table-cell">{l.name}</td>
                <td className="table-cell">
                  <button onClick={() => openEditLanguage(l)} className="text-xs font-medium text-primary hover:underline focus-ring">
                    Edit
                  </button>
                </td>
              </tr>
            ))}
            {languages.length === 0 && (
              <tr><td colSpan={3} className="px-4 py-6 text-center text-text-tertiary">No languages yet.</td></tr>
            )}
          </tbody>
        </table>
      </Card>
    </div>
  )
}
