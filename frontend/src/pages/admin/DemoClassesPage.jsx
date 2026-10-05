import { useEffect, useState } from 'react'
import { Alert } from '../../components/Alert'
import { Badge } from '../../components/Badge'
import { Button } from '../../components/Button'
import { Card, StatCard } from '../../components/Card'
import { ConfirmDialog } from '../../components/ConfirmDialog'
import { Modal } from '../../components/Modal'
import { SearchableSelect } from '../../components/SearchableSelect'
import { useApi } from '../../hooks/useApi'
import { usePaginatedList } from '../../hooks/usePaginatedList'
import { usePickerSearch } from '../../hooks/usePickerSearch'
import { formatDate } from '../../utils/date'
import { DAY_OPTIONS, formatTime } from '../../utils/schedule'

const PAYMENT_PLAN_OPTIONS = [
  { value: 'two_installments', label: 'Two installments (10th class)' },
  { value: 'three_installments', label: 'Three installments (6th, 18th class)' },
  { value: 'four_installments', label: 'Four installments (6th, 11th, 18th class)' },
]

// The class count whose worth is due upfront (before class 1) for each plan —
// mirrors the backend's PLAN_SCHEDULES first milestone.
const UPFRONT_MILESTONE = {
  two_installments: 10,
  three_installments: 6,
  four_installments: 6,
}

const EMPTY_FORM = { student: '', course: '', trainer: '', date: '', time: '' }

const EMPTY_ENROLL_FORM = {
  trainer: '', class_time: '', class_days: [], classes_total: '',
  trainer_rate_per_class: '', client_rate_per_class: '', payment_type: '', discount_percent: '0',
}

// Mirrors Trainer.rate_for() / Client.rate_for(): an explicit per-course override, else
// the entity's own default/flat rate. Used only to pre-fill the enroll form's rate
// fields — the backend recomputes the same default if the field is left blank.
function rateForCourse(entity, courseId) {
  if (!entity || !courseId) return null
  const override = (entity.course_rates || []).find((r) => String(r.course) === String(courseId))
  if (override) return override.rate_per_class
  return entity.default_rate_per_class ?? entity.rate_per_class ?? null
}

export default function DemoClassesPage() {
  const api = useApi()
  const pickerSearch = usePickerSearch()
  const [tab, setTab] = useState('scheduled')
  const [showForm, setShowForm] = useState(false)
  const [form, setForm] = useState(EMPTY_FORM)
  const [createError, setCreateError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')

  const { items: allDemoClasses, loading, reload: loadDemoClasses } = usePaginatedList('/api/demo-classes/')
  const demoClasses = allDemoClasses.filter((d) => d.status === tab)
  // Actions only ever render for scheduled/declined rows (see the Actions <td> below) —
  // on the enrolled tab every row fails both checks, so the column would be entirely
  // empty. Drop it there instead of showing a header with nothing under it.
  const hasDemoActions = demoClasses.some((d) => d.status === 'scheduled' || d.status === 'declined')
  const demoColumnCount = 7 + (hasDemoActions ? 1 : 0)

  useEffect(() => {
    loadDemoClasses().catch((err) => setError(err.message))
  }, [loadDemoClasses])

  function closeForm() {
    setShowForm(false)
    setForm(EMPTY_FORM)
    setCreateError('')
  }

  async function handleSubmit(e) {
    e.preventDefault()
    setSubmitting(true)
    setCreateError('')
    try {
      await api('/api/demo-classes/', {
        method: 'POST',
        body: {
          student: Number(form.student),
          course: Number(form.course),
          trainer: Number(form.trainer),
          date: form.date,
          time: form.time,
        },
      })
      closeForm()
      await loadDemoClasses()
    } catch (err) {
      setCreateError(err.message)
    } finally {
      setSubmitting(false)
    }
  }

  const [editTarget, setEditTarget] = useState(null)
  const [editForm, setEditForm] = useState(EMPTY_FORM)
  const [editSelectedStudent, setEditSelectedStudent] = useState(null)
  const [editSelectedCourse, setEditSelectedCourse] = useState(null)
  const [editSelectedTrainer, setEditSelectedTrainer] = useState(null)
  const [editError, setEditError] = useState('')
  const [saving, setSaving] = useState(false)

  function openEdit(demo) {
    setEditTarget(demo)
    setEditForm({
      student: String(demo.student), course: String(demo.course), trainer: String(demo.trainer),
      date: demo.date, time: (demo.time || '').slice(0, 5),
    })
    setEditSelectedStudent(null)
    setEditSelectedCourse(null)
    setEditSelectedTrainer(null)
    setEditError('')
  }

  function closeEdit() {
    setEditTarget(null)
    setEditError('')
  }

  async function handleSaveEdit(e) {
    e.preventDefault()
    setSaving(true)
    setEditError('')
    try {
      await api(`/api/demo-classes/${editTarget.id}/`, {
        method: 'PATCH',
        body: {
          student: Number(editForm.student),
          course: Number(editForm.course),
          trainer: Number(editForm.trainer),
          date: editForm.date,
          time: editForm.time,
        },
      })
      closeEdit()
      await loadDemoClasses()
    } catch (err) {
      setEditError(err.message)
    } finally {
      setSaving(false)
    }
  }

  const [declineTarget, setDeclineTarget] = useState(null)
  const [declining, setDeclining] = useState(false)
  const [declineError, setDeclineError] = useState('')

  async function handleDecline() {
    setDeclining(true)
    setDeclineError('')
    try {
      await api(`/api/demo-classes/${declineTarget}/decline/`, { method: 'POST' })
      setDeclineTarget(null)
      await loadDemoClasses()
    } catch (err) {
      setDeclineError(err.message)
    } finally {
      setDeclining(false)
    }
  }

  const [deleteTarget, setDeleteTarget] = useState(null)
  const [deleting, setDeleting] = useState(false)
  const [deleteError, setDeleteError] = useState('')

  async function handleDelete() {
    setDeleting(true)
    setDeleteError('')
    try {
      await api(`/api/demo-classes/${deleteTarget}/`, { method: 'DELETE' })
      setDeleteTarget(null)
      await loadDemoClasses()
    } catch (err) {
      setDeleteError(err.message)
    } finally {
      setDeleting(false)
    }
  }

  const [enrollTargetId, setEnrollTargetId] = useState(null)
  const [enrollForm, setEnrollForm] = useState(EMPTY_ENROLL_FORM)
  const [enrolling, setEnrolling] = useState(false)
  const [enrollError, setEnrollError] = useState('')
  // Full trainer/client/course objects (course_rates + default rate, B2C rate_per_class)
  // — fetched by id since, unlike the New Enrollment form, none of these are freshly
  // picked from a SearchableSelect result on open; rateForCourse() and the B2C total/
  // upfront preview need the full objects, not just the form's ids.
  const [enrollSelectedTrainer, setEnrollSelectedTrainer] = useState(null)
  const [enrollSelectedClient, setEnrollSelectedClient] = useState(null)
  const [enrollSelectedCourse, setEnrollSelectedCourse] = useState(null)

  function openEnroll(demo) {
    setEnrollTargetId(demo.id)
    setEnrollForm({ ...EMPTY_ENROLL_FORM, trainer: String(demo.trainer) })
    setEnrollError('')
    setEnrollSelectedTrainer(null)
    setEnrollSelectedClient(null)
    setEnrollSelectedCourse(null)
    // Default the batch count to the demo's own course length — still editable.
    api(`/api/courses/${demo.course}/`)
      .then((course) => {
        setEnrollSelectedCourse(course)
        setEnrollForm((f) => ({ ...f, classes_total: String(course.total_classes) }))
      })
      .catch(() => {})
    // Pre-fill the trainer rate from the demo's own trainer (still editable, and
    // recomputed if the admin picks a different trainer below).
    api(`/api/trainers/${demo.trainer}/`)
      .then((trainer) => {
        setEnrollSelectedTrainer(trainer)
        setEnrollForm((f) => ({ ...f, trainer_rate_per_class: String(rateForCourse(trainer, demo.course) ?? '') }))
      })
      .catch(() => {})
    // B2B only — the client rate depends on the student's client, which isn't on the
    // demo class row itself, so look the student up first.
    if (demo.student_source_type === 'B2B') {
      api(`/api/students/${demo.student}/`)
        .then((student) => {
          if (!student.client) return
          return api(`/api/clients/${student.client}/`).then((client) => {
            setEnrollSelectedClient(client)
            setEnrollForm((f) => ({ ...f, client_rate_per_class: String(rateForCourse(client, demo.course) ?? '') }))
          })
        })
        .catch(() => {})
    }
  }

  function closeEnroll() {
    setEnrollTargetId(null)
    setEnrollForm(EMPTY_ENROLL_FORM)
    setEnrollError('')
    setEnrollSelectedTrainer(null)
    setEnrollSelectedClient(null)
    setEnrollSelectedCourse(null)
  }

  function toggleEnrollDay(code) {
    setEnrollForm((f) => ({
      ...f,
      class_days: f.class_days.includes(code) ? f.class_days.filter((d) => d !== code) : [...f.class_days, code],
    }))
  }

  async function handleEnroll(e) {
    e.preventDefault()
    setEnrolling(true)
    setEnrollError('')
    try {
      await api(`/api/demo-classes/${enrollTargetId}/enroll/`, {
        method: 'POST',
        body: {
          trainer: Number(enrollForm.trainer),
          class_time: enrollForm.class_time,
          class_days: enrollForm.class_days.join(','),
          classes_total: Number(enrollForm.classes_total) || undefined,
          ...(enrollForm.trainer_rate_per_class !== '' ? { trainer_rate_per_class: enrollForm.trainer_rate_per_class } : {}),
          ...(enrollTarget?.student_source_type === 'B2B' && enrollForm.client_rate_per_class !== '' ? {
            client_rate_per_class: enrollForm.client_rate_per_class,
          } : {}),
          ...(enrollTarget?.student_source_type === 'B2C' ? {
            payment_type: enrollForm.payment_type,
            discount_percent: enrollForm.discount_percent || '0',
          } : {}),
        },
      })
      closeEnroll()
      await loadDemoClasses()
    } catch (err) {
      setEnrollError(err.message)
    } finally {
      setEnrolling(false)
    }
  }

  const enrollTarget = allDemoClasses.find((d) => d.id === enrollTargetId)

  // B2C payment-plan preview — mirrors EnrollmentsPage.jsx's New Enrollment form
  // exactly (see total_amount_for_discount() / upfront_payment_for() in
  // enrollments/services.py, which compute the authoritative amounts server-side).
  const enrollUpfrontMilestone = UPFRONT_MILESTONE[enrollForm.payment_type]
  const enrollClassesTotal = Number(enrollForm.classes_total) || null
  const enrollStandardTotal =
    enrollSelectedCourse?.rate_per_class && enrollClassesTotal
      ? Number(enrollSelectedCourse.rate_per_class) * enrollClassesTotal
      : null
  const enrollDiscountPercent = enrollForm.discount_percent === '' ? 0 : Number(enrollForm.discount_percent)
  const enrollDiscountedTotal =
    enrollStandardTotal != null ? Math.round(enrollStandardTotal * (1 - enrollDiscountPercent / 100) * 100) / 100 : null
  const enrollUpfrontPreview =
    enrollDiscountedTotal != null && enrollUpfrontMilestone && enrollClassesTotal
      ? Math.round(enrollUpfrontMilestone * (enrollDiscountedTotal / enrollClassesTotal))
      : null

  const enrolledCount = allDemoClasses.filter((d) => d.status === 'enrolled').length
  const declinedCount = allDemoClasses.filter((d) => d.status === 'declined').length
  // Still-scheduled (undecided) demos don't count either way — the rate only
  // reflects demos that have actually reached an outcome so far.
  const decidedCount = enrolledCount + declinedCount
  const conversionRate = decidedCount > 0 ? Math.round((enrolledCount / decidedCount) * 100) : null

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-2xl font-semibold text-navy">Demo Classes</h1>
        <Button onClick={() => { setShowForm(true); setCreateError('') }}>+ New demo class</Button>
      </div>

      <Alert className="mb-4">{error}</Alert>

      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4 mb-6">
        <StatCard label="Total demo classes" value={allDemoClasses.length} accentClass="text-navy" />
        <StatCard label="Enrolled" value={enrolledCount} accentClass="text-success" />
        <StatCard label="Declined" value={declinedCount} accentClass="text-error" />
        <StatCard
          label="Conversion rate"
          value={conversionRate != null ? `${conversionRate}%` : '—'}
          accentClass="text-brand-violet"
        />
      </div>

      <Modal open={showForm} onClose={closeForm} title="New demo class">
        <form onSubmit={handleSubmit} className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <SearchableSelect
            required
            placeholder="Search student…"
            value={form.student}
            onChange={(v) => setForm((f) => ({ ...f, student: v }))}
            loadOptions={pickerSearch.students}
          />
          <SearchableSelect
            required
            placeholder="Search course…"
            value={form.course}
            onChange={(v) => setForm((f) => ({ ...f, course: v }))}
            loadOptions={pickerSearch.courses}
          />
          <SearchableSelect
            required
            placeholder="Search trainer…"
            value={form.trainer}
            onChange={(v) => setForm((f) => ({ ...f, trainer: v }))}
            loadOptions={(q) => pickerSearch.trainers(q, { course: form.course, student: form.student })}
          />
          <input
            required
            type="date"
            value={form.date}
            onChange={(e) => setForm({ ...form, date: e.target.value })}
            className="input"
          />
          <input
            required
            type="time"
            value={form.time}
            onChange={(e) => setForm({ ...form, time: e.target.value })}
            className="input"
          />
          <Alert className="sm:col-span-2">{createError}</Alert>
          <div className="sm:col-span-2 flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={closeForm}>
              Cancel
            </Button>
            <Button type="submit" disabled={submitting}>
              {submitting ? 'Creating…' : 'Create demo class'}
            </Button>
          </div>
        </form>
      </Modal>

      <Modal open={Boolean(editTarget)} onClose={closeEdit} title="Edit demo class">
        <form onSubmit={handleSaveEdit} className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <SearchableSelect
            required
            placeholder="Search student…"
            value={editForm.student}
            selectedLabel={editSelectedStudent?.name || editTarget?.student_name}
            onChange={(v, student) => { setEditSelectedStudent(student); setEditForm((f) => ({ ...f, student: v })) }}
            loadOptions={pickerSearch.students}
          />
          <SearchableSelect
            required
            placeholder="Search course…"
            value={editForm.course}
            selectedLabel={editSelectedCourse?.name || editTarget?.course_name}
            onChange={(v, course) => { setEditSelectedCourse(course); setEditForm((f) => ({ ...f, course: v })) }}
            loadOptions={pickerSearch.courses}
          />
          <SearchableSelect
            required
            placeholder="Search trainer…"
            value={editForm.trainer}
            selectedLabel={editSelectedTrainer?.name || editTarget?.trainer_name}
            onChange={(v, trainer) => { setEditSelectedTrainer(trainer); setEditForm((f) => ({ ...f, trainer: v })) }}
            loadOptions={(q) => pickerSearch.trainers(q, { course: editForm.course, student: editForm.student })}
          />
          <input
            required
            type="date"
            value={editForm.date}
            onChange={(e) => setEditForm({ ...editForm, date: e.target.value })}
            className="input"
          />
          <input
            required
            type="time"
            value={editForm.time}
            onChange={(e) => setEditForm({ ...editForm, time: e.target.value })}
            className="input"
          />
          <Alert className="sm:col-span-2">{editError}</Alert>
          <div className="sm:col-span-2 flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={closeEdit}>
              Cancel
            </Button>
            <Button type="submit" disabled={saving}>
              {saving ? 'Saving…' : 'Save changes'}
            </Button>
          </div>
        </form>
      </Modal>

      <Modal open={enrollTargetId != null} onClose={closeEnroll} title="Enroll in course" maxWidthClass="max-w-2xl">
        <form onSubmit={handleEnroll} className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <p className="sm:col-span-2 text-sm text-text-secondary">
            Enrolling <strong>{enrollTarget?.student_name}</strong> — {enrollTarget?.course_name}.
          </p>
          <SearchableSelect
            required
            placeholder="Search trainer…"
            value={enrollForm.trainer}
            selectedLabel={enrollSelectedTrainer?.name || enrollTarget?.trainer_name}
            onChange={(v, trainer) => {
              setEnrollSelectedTrainer(trainer)
              setEnrollForm((f) => ({
                ...f,
                trainer: v,
                trainer_rate_per_class: trainer ? String(rateForCourse(trainer, enrollTarget?.course) ?? '') : f.trainer_rate_per_class,
              }))
            }}
            loadOptions={(q) => pickerSearch.trainers(q, { course: enrollTarget?.course, student: enrollTarget?.student })}
          />
          <input
            required
            type="time"
            value={enrollForm.class_time}
            onChange={(e) => setEnrollForm({ ...enrollForm, class_time: e.target.value })}
            className="input"
          />
          <div>
            <label className="block text-xs text-text-secondary mb-1">Batch count (total classes)</label>
            <input
              required
              type="number"
              min="1"
              placeholder="Batch count"
              value={enrollForm.classes_total}
              onChange={(e) => setEnrollForm({ ...enrollForm, classes_total: e.target.value })}
              className="input"
            />
          </div>
          <div>
            <label className="block text-xs text-text-secondary mb-1">Trainer rate/class (₹)</label>
            <input
              type="number"
              min="0"
              step="0.01"
              placeholder="Trainer rate/class"
              value={enrollForm.trainer_rate_per_class}
              onChange={(e) => setEnrollForm({ ...enrollForm, trainer_rate_per_class: e.target.value })}
              className="input"
            />
          </div>
          <div className="sm:col-span-2">
            <p className="text-sm text-text-secondary mb-1">Class days</p>
            <div className="flex flex-wrap gap-2">
              {DAY_OPTIONS.map((d) => (
                <Button
                  key={d.code}
                  type="button"
                  size="sm"
                  variant={enrollForm.class_days.includes(d.code) ? 'primary' : 'secondary'}
                  onClick={() => toggleEnrollDay(d.code)}
                >
                  {d.label}
                </Button>
              ))}
            </div>
          </div>
          {enrollTarget?.student_source_type === 'B2B' && (
            <>
              <div className="self-start">
                <label className="block text-xs text-text-secondary mb-1">Client</label>
                <div className="input bg-surface-sunken font-medium text-navy">
                  {enrollSelectedClient?.company_name || '— no client set on this student'}
                </div>
              </div>
              <div>
                <label className="block text-xs text-text-secondary mb-1">Client rate/class (₹)</label>
                <input
                  type="number"
                  min="0"
                  step="0.01"
                  placeholder="Client rate/class"
                  value={enrollForm.client_rate_per_class}
                  onChange={(e) => setEnrollForm({ ...enrollForm, client_rate_per_class: e.target.value })}
                  className="input"
                />
              </div>
            </>
          )}
          {enrollTarget?.student_source_type === 'B2C' && (
            <>
              <div className="self-start">
                <label className="block text-xs text-text-secondary mb-1">Payment plan</label>
                <select
                  required
                  value={enrollForm.payment_type}
                  onChange={(e) => setEnrollForm({ ...enrollForm, payment_type: e.target.value })}
                  className="input"
                >
                  <option value="">Select payment plan…</option>
                  {PAYMENT_PLAN_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>{o.label}</option>
                  ))}
                </select>
              </div>
              <div className="self-start">
                <label className="block text-xs text-text-secondary mb-1">Course rate</label>
                <div className="input bg-surface-sunken font-medium text-navy">
                  {enrollSelectedCourse?.rate_per_class ? `₹${enrollSelectedCourse.rate_per_class}/class` : '—'}
                </div>
              </div>
              <div className="self-start">
                <label className="block text-xs text-text-secondary mb-1">Discount %</label>
                <input
                  required
                  type="number"
                  min="0"
                  max="15"
                  step="0.01"
                  placeholder="Discount %"
                  value={enrollForm.discount_percent}
                  onChange={(e) => setEnrollForm({ ...enrollForm, discount_percent: e.target.value })}
                  className="input"
                />
                {enrollStandardTotal != null && (
                  <p className="text-xs text-text-tertiary mt-1">
                    Standard total ₹{enrollStandardTotal} → after {enrollDiscountPercent || 0}% off: ₹{enrollDiscountedTotal} (max 15% discount)
                  </p>
                )}
              </div>
              <div className="self-start">
                <label className="block text-xs text-text-secondary mb-1">Due before class 1</label>
                <div className="input bg-surface-sunken font-medium text-navy">
                  {enrollUpfrontPreview != null ? `₹${enrollUpfrontPreview}` : '—'}
                </div>
              </div>
              {enrollForm.payment_type && (
                <p className="sm:col-span-2 text-xs text-text-tertiary -mt-2">
                  Upfront amount = {enrollUpfrontMilestone} classes × this plan's effective rate (discounted total ÷ total
                  classes), rounded to the nearest rupee.
                </p>
              )}
            </>
          )}
          <Alert className="sm:col-span-2">{enrollError}</Alert>
          <div className="sm:col-span-2 flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={closeEnroll}>
              Cancel
            </Button>
            <Button type="submit" variant="success" disabled={enrolling}>
              {enrolling ? 'Enrolling…' : 'Enroll'}
            </Button>
          </div>
        </form>
      </Modal>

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
              <th className="table-head-cell">Student</th>
              <th className="table-head-cell">Course</th>
              <th className="table-head-cell">Trainer</th>
              <th className="table-head-cell">Date</th>
              <th className="table-head-cell">Time</th>
              <th className="table-head-cell">Status</th>
              {hasDemoActions && <th className="table-head-cell">Actions</th>}
            </tr>
          </thead>
          <tbody>
            {demoClasses.map((d, i) => (
              <tr key={d.id} className="table-row">
                <td className="table-cell text-text-tertiary">{i + 1}</td>
                <td className="table-cell">{d.student_name}</td>
                <td className="table-cell">{d.course_name}</td>
                <td className="table-cell">{d.trainer_name}</td>
                <td className="table-cell">{formatDate(d.date)}</td>
                <td className="table-cell">{formatTime(d.time)}</td>
                <td className="table-cell"><Badge status={d.status} /></td>
                {hasDemoActions && (
                <td className="table-cell whitespace-nowrap space-x-3">
                  {d.status === 'scheduled' && (
                    <>
                      <button onClick={() => openEdit(d)} className="font-medium text-primary hover:underline focus-ring">
                        Edit
                      </button>
                      <button onClick={() => openEnroll(d)} className="font-medium text-primary hover:underline focus-ring">
                        Enroll
                      </button>
                      <button
                        onClick={() => { setDeclineTarget(d.id); setDeclineError('') }}
                        className="font-medium text-error hover:underline focus-ring"
                      >
                        Decline
                      </button>
                    </>
                  )}
                  {(d.status === 'scheduled' || d.status === 'declined') && (
                    <button
                      onClick={() => { setDeleteTarget(d.id); setDeleteError('') }}
                      className="font-medium text-error hover:underline focus-ring"
                    >
                      Delete
                    </button>
                  )}
                </td>
                )}
              </tr>
            ))}
            {!loading && demoClasses.length === 0 && (
              <tr><td colSpan={demoColumnCount} className="table-cell text-center text-gray-400">No demo classes here.</td></tr>
            )}
          </tbody>
        </table>
      </Card>

      <ConfirmDialog
        open={Boolean(declineTarget)}
        onClose={() => { setDeclineTarget(null); setDeclineError('') }}
        onConfirm={handleDecline}
        title="Decline demo class"
        message="Mark this demo class as declined? The parent didn't enroll."
        confirmLabel="Decline"
        busyLabel="Declining…"
        danger
        busy={declining}
        error={declineError}
      />

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onClose={() => { setDeleteTarget(null); setDeleteError('') }}
        onConfirm={handleDelete}
        title="Delete demo class"
        message="Delete this demo class? This cannot be undone."
        confirmLabel="Delete"
        busyLabel="Deleting…"
        danger
        busy={deleting}
        error={deleteError}
      />
    </div>
  )
}
