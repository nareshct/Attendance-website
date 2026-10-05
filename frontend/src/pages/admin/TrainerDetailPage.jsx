import { Fragment, useCallback, useEffect, useState } from 'react'
import { Link, useLocation, useParams } from 'react-router-dom'
import { ActiveStudentsModal } from '../../components/ActiveStudentsModal'
import { Alert } from '../../components/Alert'
import { ArchiveTrainerModal } from '../../components/ArchiveTrainerModal'
import { AvailabilityEditor } from '../../components/AvailabilityEditor'
import { Badge } from '../../components/Badge'
import { Button } from '../../components/Button'
import { Card } from '../../components/Card'
import { ConfirmDialog } from '../../components/ConfirmDialog'
import { Modal } from '../../components/Modal'
import { WeeklyScheduleGrid } from '../../components/WeeklyScheduleGrid'
import { useApi } from '../../hooks/useApi'
import { formatDate, formatDateRange } from '../../utils/date'
import { formatAvailability } from '../../utils/schedule'

function pad(n) {
  return String(n).padStart(2, '0')
}

function isoDate(y, m, d) {
  return `${y}-${pad(m + 1)}-${pad(d)}`
}

// Mirrors the backend's fixed 1st-15th / 16th-end-of-month billing cycle split.
function cycleBoundsFor(dateObj) {
  const y = dateObj.getFullYear()
  const m = dateObj.getMonth()
  const day = dateObj.getDate()
  if (day <= 15) return { start: isoDate(y, m, 1), end: isoDate(y, m, 15) }
  const lastDay = new Date(y, m + 1, 0).getDate()
  return { start: isoDate(y, m, 16), end: isoDate(y, m, lastDay) }
}

function lastCycleBoundsFor(dateObj) {
  const y = dateObj.getFullYear()
  const m = dateObj.getMonth()
  const day = dateObj.getDate()
  if (day <= 15) return cycleBoundsFor(new Date(y, m, 0)) // last day of previous month
  return { start: isoDate(y, m, 1), end: isoDate(y, m, 15) }
}

export default function TrainerDetailPage() {
  const { id } = useParams()
  const location = useLocation()
  const backTo = location.state?.from || '/admin/trainers'
  const backLabel = location.state?.fromLabel || 'Back to trainers'
  const api = useApi()
  const [trainer, setTrainer] = useState(null)
  const [payouts, setPayouts] = useState([])
  const [openCycles, setOpenCycles] = useState([])
  const [courses, setCourses] = useState([])
  const [enrollments, setEnrollments] = useState([])
  const [demoClasses, setDemoClasses] = useState([])
  const [languages, setLanguages] = useState([])
  const [attendance, setAttendance] = useState([])
  const [attendanceRequests, setAttendanceRequests] = useState([])
  const [error, setError] = useState('')

  const [deletingAttendanceId, setDeletingAttendanceId] = useState(null)
  const [deletingAttendance, setDeletingAttendance] = useState(false)
  const [deleteAttendanceError, setDeleteAttendanceError] = useState('')
  const [showRateForm, setShowRateForm] = useState(false)
  const [rateForm, setRateForm] = useState({ course: '', rate_per_class: '' })
  const [submitting, setSubmitting] = useState(false)
  const [deletingRateId, setDeletingRateId] = useState(null)
  const [rateError, setRateError] = useState('')

  const [showResetForm, setShowResetForm] = useState(false)
  const [resetForm, setResetForm] = useState({ new_password: '', confirm_password: '' })
  const [resetError, setResetError] = useState('')
  const [resetSuccess, setResetSuccess] = useState(false)
  const [resetting, setResetting] = useState(false)

  const [editingProfile, setEditingProfile] = useState(false)
  const [profileForm, setProfileForm] = useState(null)
  const [profileError, setProfileError] = useState('')
  const [savingProfile, setSavingProfile] = useState(false)

  const [showArchiveModal, setShowArchiveModal] = useState(false)
  const [unarchiving, setUnarchiving] = useState(false)
  const [unarchiveError, setUnarchiveError] = useState('')

  const [showActiveStudents, setShowActiveStudents] = useState(false)

  const loadTrainer = useCallback(async () => {
    setTrainer(await api(`/api/trainers/${id}/`))
  }, [api, id])

  const loadCurrentCycle = useCallback(() => {
    return api(`/api/trainers/${id}/current-cycle/`).then(setOpenCycles)
  }, [api, id])

  const loadAttendance = useCallback(() => {
    const { start } = lastCycleBoundsFor(new Date())
    return api(`/api/attendance/?trainer=${id}&start=${start}`).then(setAttendance)
  }, [api, id])

  useEffect(() => {
    loadTrainer().catch((err) => setError(err.message))
    api(`/api/payouts/?trainer=${id}`).then(setPayouts).catch((err) => setError(err.message))
    api('/api/courses/').then(setCourses).catch(() => {})
    api('/api/languages/').then(setLanguages).catch(() => {})
    api(`/api/enrollments/?trainer=${id}`).then(setEnrollments).catch((err) => setError(err.message))
    api(`/api/demo-classes/?trainer=${id}`).then(setDemoClasses).catch(() => {})
    api(`/api/attendance-requests/?trainer=${id}`).then(setAttendanceRequests).catch((err) => setError(err.message))
    loadCurrentCycle().catch((err) => setError(err.message))
    loadAttendance().catch((err) => setError(err.message))
  }, [api, id, loadTrainer, loadCurrentCycle, loadAttendance])

  function openDeleteAttendance(attendanceId) {
    setDeletingAttendanceId(attendanceId)
    setDeleteAttendanceError('')
  }

  function closeDeleteAttendance() {
    setDeletingAttendanceId(null)
    setDeleteAttendanceError('')
  }

  async function confirmDeleteAttendance() {
    const attendanceId = deletingAttendanceId
    setDeletingAttendance(true)
    setDeleteAttendanceError('')
    try {
      await api(`/api/attendance/${attendanceId}/`, { method: 'DELETE' })
      setAttendance((prev) => prev.filter((a) => a.id !== attendanceId))
      setDeletingAttendanceId(null)
      await loadCurrentCycle()
    } catch (err) {
      setDeleteAttendanceError(err.message)
    } finally {
      setDeletingAttendance(false)
    }
  }

  async function handleAddRate(e) {
    e.preventDefault()
    setSubmitting(true)
    setRateError('')
    try {
      await api('/api/trainer-rates/', {
        method: 'POST',
        body: { trainer: Number(id), course: Number(rateForm.course), rate_per_class: rateForm.rate_per_class },
      })
      setRateForm({ course: '', rate_per_class: '' })
      setShowRateForm(false)
      await loadTrainer()
      await loadCurrentCycle()
    } catch (err) {
      setRateError(err.message)
    } finally {
      setSubmitting(false)
    }
  }

  const [rateDeleteTarget, setRateDeleteTarget] = useState(null)

  async function handleDeleteRate() {
    const rateId = rateDeleteTarget
    setDeletingRateId(rateId)
    setRateError('')
    try {
      await api(`/api/trainer-rates/${rateId}/`, { method: 'DELETE' })
      setRateDeleteTarget(null)
      await loadTrainer()
      await loadCurrentCycle()
    } catch (err) {
      setRateError(err.message)
    } finally {
      setDeletingRateId(null)
    }
  }

  const [editingRateId, setEditingRateId] = useState(null)
  const [editingRateAmount, setEditingRateAmount] = useState('')

  function openEditRate(rate) {
    setEditingRateId(rate.id)
    setEditingRateAmount(rate.rate_per_class)
    setRateError('')
  }

  async function handleSaveRateEdit(rateId) {
    setSubmitting(true)
    setRateError('')
    try {
      await api(`/api/trainer-rates/${rateId}/`, { method: 'PATCH', body: { rate_per_class: editingRateAmount } })
      setEditingRateId(null)
      await loadTrainer()
      await loadCurrentCycle()
    } catch (err) {
      setRateError(err.message)
    } finally {
      setSubmitting(false)
    }
  }

  function openEditProfile() {
    setProfileForm({
      name: trainer.name,
      phone_number: trainer.phone_number,
      place: trainer.place,
      default_rate_per_class: trainer.default_rate_per_class ?? '',
      qualified_courses: trainer.qualified_courses,
      languages: trainer.languages,
      availability: trainer.availability,
    })
    setProfileError('')
    setRateError('')
    setEditingProfile(true)
  }

  function toggleProfileQualifiedCourse(courseId) {
    setProfileForm((f) => ({
      ...f,
      qualified_courses: f.qualified_courses.includes(courseId)
        ? f.qualified_courses.filter((c) => c !== courseId)
        : [...f.qualified_courses, courseId],
    }))
  }

  function toggleProfileLanguage(languageId) {
    setProfileForm((f) => ({
      ...f,
      languages: f.languages.includes(languageId)
        ? f.languages.filter((l) => l !== languageId)
        : [...f.languages, languageId],
    }))
  }

  function closeEditProfile() {
    setEditingProfile(false)
    setProfileForm(null)
    setProfileError('')
    setShowRateForm(false)
    setRateForm({ course: '', rate_per_class: '' })
    setRateError('')
    setEditingRateId(null)
  }

  async function handleSaveProfile(e) {
    e.preventDefault()
    setSavingProfile(true)
    setProfileError('')
    try {
      await api(`/api/trainers/${id}/`, { method: 'PATCH', body: profileForm })
      closeEditProfile()
      await loadTrainer()
      await loadCurrentCycle()
    } catch (err) {
      setProfileError(err.message)
    } finally {
      setSavingProfile(false)
    }
  }

  async function handleResetPassword(e) {
    e.preventDefault()
    setResetError('')
    setResetSuccess(false)

    if (resetForm.new_password !== resetForm.confirm_password) {
      setResetError('New password and confirmation do not match.')
      return
    }

    setResetting(true)
    try {
      await api(`/api/trainers/${id}/reset-password/`, {
        method: 'POST',
        body: { new_password: resetForm.new_password },
      })
      setResetForm({ new_password: '', confirm_password: '' })
      setResetSuccess(true)
    } catch (err) {
      setResetError(err.message)
    } finally {
      setResetting(false)
    }
  }

  async function handleUnarchive() {
    setUnarchiving(true)
    setUnarchiveError('')
    try {
      await api(`/api/trainers/${id}/unarchive/`, { method: 'POST' })
      await loadTrainer()
    } catch (err) {
      setUnarchiveError(err.message)
    } finally {
      setUnarchiving(false)
    }
  }

  if (error && !trainer) return <Alert>{error}</Alert>
  if (!trainer) return <p className="text-text-tertiary text-sm">Loading…</p>

  const ratedCourseIds = new Set(trainer.course_rates.map((r) => r.course))
  const availableCourses = courses.filter((c) => !ratedCourseIds.has(c.id))

  const visibleAttendance = [...attendance].sort((a, b) => b.date.localeCompare(a.date))

  const ongoingEnrollments = enrollments.filter((e) => e.status === 'ongoing' || e.status === 'paused')

  // 'late_entry' only — a 'duplicate_day' ("second class same day") approval isn't a
  // late entry, so it shouldn't count toward a stat labeled "Late requests approved".
  const approvedRequestsCount = attendanceRequests.filter(
    (r) => r.status === 'approved' && r.request_type === 'late_entry'
  ).length
  // Deliberately excludes the live, still-open current cycle — that amount isn't due
  // yet (a cycle has to close before it becomes an actual Payout that can be marked paid).
  const pendingPayoutTotal = payouts
    .filter((p) => p.paid_status === 'pending')
    .reduce((sum, p) => sum + Number(p.total_amount), 0)

  // Still-scheduled (undecided) demos don't count either way — only demos that
  // have actually reached an outcome factor into this trainer's rate.
  const demoEnrolledCount = demoClasses.filter((d) => d.status === 'enrolled').length
  const demoDecidedCount = demoEnrolledCount + demoClasses.filter((d) => d.status === 'declined').length
  const demoConversionRate = demoDecidedCount > 0 ? Math.round((demoEnrolledCount / demoDecidedCount) * 100) : null

  // Normally there's only ever one open cycle (today's) and it only ever appears as
  // either the live "still open" row or a real Payout row, never both — Payout rows
  // only exist for cycles that have formally closed. But two things can break that
  // one-cycle assumption, both handled per-cycle below since either can happen to
  // any of them independently:
  //
  // 1. An admin can settle just one trainer's current cycle early (see
  //    TrainerViewSet.settle_current_cycle, used when archiving someone with unpaid
  //    current-cycle earnings) without closing the cycle for anyone else, so a real
  //    Payout can exist for a cycle that's still "open". Once that's happened, show
  //    the real (possibly paid/cancelled) row instead of the misleading live "open" one.
  //
  //    But that settled Payout is a snapshot — current_cycle_summary() keeps
  //    recomputing live off Attendance/PayoutAdjustment, so if the trainer teaches
  //    (or gets a late request approved) again in this same still-open cycle after
  //    settling, the live total moves past what the Payout recorded. Comparing
  //    amounts (not just existence) catches that; `additional` then surfaces the
  //    newly-accrued delta instead of silently swallowing it into the settled row's
  //    stale figure. Mirrors current_cycle_fully_settled in
  //    trainers/services.get_archive_blockers().
  //
  // 2. A cycle can be left 'open' if nobody closed it before the next one started —
  //    TrainerViewSet.current_cycle now returns every open cycle, not just the one
  //    matching today's date, specifically so a forgotten older cycle's real
  //    earnings still show up here instead of silently disappearing once the
  //    calendar rolls into the next one.
  const openCycleRows = openCycles.map((oc) => {
    const matchingPayout = payouts.find(
      (p) => p.cycle_start === oc.cycle_start && p.cycle_end === oc.cycle_end,
    )
    const fullySettled = matchingPayout && Number(matchingPayout.total_amount) === Number(oc.total_amount)
    const additional = matchingPayout && !fullySettled
      ? {
        classes: oc.total_classes - matchingPayout.total_classes,
        amount: (Number(oc.total_amount) - Number(matchingPayout.total_amount)).toFixed(2),
      }
      : null
    return { ...oc, matchingPayout, additional }
  })

  return (
    <div>
      <Link to={backTo} className="text-sm font-medium text-primary hover:underline focus-ring">&larr; {backLabel}</Link>

      <div className="flex flex-wrap items-center justify-between gap-3 mt-3 mb-6">
        <h1 className="text-2xl font-semibold text-navy">{trainer.name}</h1>
        <div className="flex flex-wrap items-center gap-3">
          <Badge status={trainer.status} />
          {!editingProfile && <Button variant="success" onClick={openEditProfile}>Edit details</Button>}
          {trainer.status === 'active' ? (
            <Button variant="secondary" onClick={() => setShowArchiveModal(true)}>Archive</Button>
          ) : (
            <Button variant="secondary" disabled={unarchiving} onClick={handleUnarchive}>
              {unarchiving ? 'Unarchiving…' : 'Unarchive'}
            </Button>
          )}
        </div>
      </div>

      <Alert className="mb-4">{error}</Alert>
      <Alert className="mb-4">{unarchiveError}</Alert>

      <Card className="mb-6">
        <dl className="grid grid-cols-2 sm:grid-cols-4 gap-4 text-sm mb-4">
          <div><dt className="text-text-secondary">Trainer ID</dt><dd className="font-mono">{trainer.trainer_id}</dd></div>
          <div>
            <dt className="text-text-secondary">Phone</dt>
            <dd>{trainer.phone_number}</dd>
          </div>
          <div><dt className="text-text-secondary">Place</dt><dd>{trainer.place}</dd></div>
          <div>
            <dt className="text-text-secondary">Default rate per class</dt>
            <dd>{trainer.default_rate_per_class != null ? `₹${trainer.default_rate_per_class}` : '—'}</dd>
          </div>
          <div>
            <dt className="text-text-secondary">Active students</dt>
            <dd className="flex items-center gap-2">
              <span>{ongoingEnrollments.length}</span>
              {ongoingEnrollments.length > 0 && (
                <button
                  type="button"
                  onClick={() => setShowActiveStudents(true)}
                  className="text-xs font-medium text-primary hover:underline focus-ring"
                >
                  Details
                </button>
              )}
            </dd>
          </div>
          <div>
            <dt className="text-text-secondary">Late requests approved</dt>
            <dd>{approvedRequestsCount}</dd>
          </div>
          <div>
            <dt className="text-text-secondary">Payout pending</dt>
            <dd>₹{pendingPayoutTotal}</dd>
          </div>
          <div>
            <dt className="text-text-secondary">Demo → enrollment rate</dt>
            <dd>{demoConversionRate != null ? `${demoConversionRate}%` : '—'}</dd>
          </div>
        </dl>

        <div className="mt-4 pt-4 border-t border-gray-100">
          <h3 className="text-sm font-semibold text-navy mb-2">Courses this trainer can teach</h3>
          <p className="text-sm text-text-secondary">
            {trainer.qualified_course_names.length > 0 ? trainer.qualified_course_names.join(', ') : 'All courses'}
          </p>
        </div>

        <div className="mt-4 pt-4 border-t border-gray-100">
          <h3 className="text-sm font-semibold text-navy mb-2">Languages this trainer can teach in</h3>
          <p className="text-sm text-text-secondary">
            {trainer.language_names.length > 0 ? trainer.language_names.join(', ') : 'All languages'}
          </p>
        </div>

        <div className="mt-4 pt-4 border-t border-gray-100">
          <h3 className="text-sm font-semibold text-navy mb-2">Availability</h3>
          <p className="text-sm text-text-secondary">{formatAvailability(trainer.availability)}</p>
        </div>

        {trainer.course_rates.length > 0 && (
          <div className="mt-4 pt-4 border-t border-gray-100">
            <h3 className="text-sm font-semibold text-navy mb-2">Course-specific overrides</h3>
            <ul className="space-y-2">
              {trainer.course_rates.map((r) => (
                <li key={r.id} className="text-sm">
                  {r.course_name} <span className="text-text-secondary">· ₹{r.rate_per_class}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        {trainer.enrollment_rate_overrides.length > 0 && (
          <div className="mt-4 pt-4 border-t border-gray-100">
            <h3 className="text-sm font-semibold text-navy mb-2">Enrollment-specific rates</h3>
            <ul className="space-y-2">
              {trainer.enrollment_rate_overrides.map((o) => (
                <li key={o.enrollment} className="text-sm">
                  {o.student_name} — {o.course_name} (Batch {o.batch_number}) <span className="text-text-secondary">· ₹{o.rate_per_class}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        <button
          onClick={() => {
            setShowResetForm(true)
            setResetError('')
            setResetSuccess(false)
          }}
          className="mt-4 pt-4 border-t border-gray-100 block text-xs font-medium text-primary hover:underline focus-ring"
        >
          Reset password
        </button>
      </Card>

      <Modal
        open={showResetForm}
        onClose={() => {
          setShowResetForm(false)
          setResetForm({ new_password: '', confirm_password: '' })
          setResetError('')
          setResetSuccess(false)
        }}
        title="Reset password"
      >
        <form onSubmit={handleResetPassword} className="space-y-3">
          <input
            required
            type="password"
            placeholder="New password"
            autoComplete="new-password"
            value={resetForm.new_password}
            onChange={(e) => setResetForm({ ...resetForm, new_password: e.target.value })}
            className="input"
          />
          <input
            required
            type="password"
            placeholder="Confirm new password"
            autoComplete="new-password"
            value={resetForm.confirm_password}
            onChange={(e) => setResetForm({ ...resetForm, confirm_password: e.target.value })}
            className="input"
          />
          <Alert>{resetError}</Alert>
          {resetSuccess && <p className="text-xs text-success">Password reset successfully.</p>}
          <Button disabled={resetting} type="submit">
            {resetting ? 'Saving…' : 'Save new password'}
          </Button>
        </form>
      </Modal>

      <Modal open={editingProfile} onClose={closeEditProfile} title="Edit trainer details" maxWidthClass="max-w-2xl">
        <form onSubmit={handleSaveProfile} className="grid grid-cols-1 sm:grid-cols-3 gap-3 mb-4 pb-4 border-b border-gray-100">
          <div>
            <label className="block text-xs text-text-secondary mb-1">Name</label>
            <input required value={profileForm?.name ?? ''} onChange={(e) => setProfileForm({ ...profileForm, name: e.target.value })} className="input" />
          </div>
          <div>
            <label className="block text-xs text-text-secondary mb-1">Phone</label>
            <input required value={profileForm?.phone_number ?? ''} onChange={(e) => setProfileForm({ ...profileForm, phone_number: e.target.value })} className="input" />
          </div>
          <div>
            <label className="block text-xs text-text-secondary mb-1">Place</label>
            <input required value={profileForm?.place ?? ''} onChange={(e) => setProfileForm({ ...profileForm, place: e.target.value })} className="input" />
          </div>
          <div>
            <label className="block text-xs text-text-secondary mb-1">Default rate per class (₹)</label>
            <input
              required
              type="number"
              step="0.01"
              min="0"
              value={profileForm?.default_rate_per_class ?? ''}
              onChange={(e) => setProfileForm({ ...profileForm, default_rate_per_class: e.target.value })}
              className="input"
            />
          </div>
          <div className="sm:col-span-3">
            <label className="block text-xs text-text-secondary mb-1">Courses this trainer can teach</label>
            <p className="text-xs text-text-tertiary mb-2">Leave none selected to allow every course.</p>
            <div className="flex flex-wrap gap-2">
              {courses.map((c) => (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => toggleProfileQualifiedCourse(c.id)}
                  className={`text-xs rounded-lg px-3 py-1.5 border transition-colors duration-150 ease-out ${
                    profileForm?.qualified_courses.includes(c.id)
                      ? 'bg-primary text-white border-primary'
                      : 'bg-white border-gray-300 text-navy hover:bg-surface-sunken'
                  }`}
                >
                  {c.name}
                </button>
              ))}
            </div>
          </div>
          <div className="sm:col-span-3">
            <label className="block text-xs text-text-secondary mb-1">Languages this trainer can teach in</label>
            <p className="text-xs text-text-tertiary mb-2">Leave none selected to allow every language.</p>
            <div className="flex flex-wrap gap-2">
              {languages.map((l) => (
                <button
                  key={l.id}
                  type="button"
                  onClick={() => toggleProfileLanguage(l.id)}
                  className={`text-xs rounded-lg px-3 py-1.5 border transition-colors duration-150 ease-out ${
                    profileForm?.languages.includes(l.id)
                      ? 'bg-primary text-white border-primary'
                      : 'bg-white border-gray-300 text-navy hover:bg-surface-sunken'
                  }`}
                >
                  {l.name}
                </button>
              ))}
            </div>
          </div>
          <div className="sm:col-span-3">
            <label className="block text-xs text-text-secondary mb-1">Availability</label>
            <p className="text-xs text-text-tertiary mb-2">
              Leave every day unchecked to allow scheduling anytime.
            </p>
            {profileForm && (
              <AvailabilityEditor
                value={profileForm.availability}
                onChange={(availability) => setProfileForm({ ...profileForm, availability })}
              />
            )}
          </div>
          <Alert className="sm:col-span-3">{profileError}</Alert>
          <div className="sm:col-span-3 flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={closeEditProfile}>
              Cancel
            </Button>
            <Button type="submit" variant="success" disabled={savingProfile}>
              {savingProfile ? 'Saving…' : 'Save'}
            </Button>
          </div>
        </form>

        <div>
          <div className="flex items-center justify-between mb-1">
            <h3 className="text-sm font-semibold text-navy">Course-specific overrides</h3>
            <button
              type="button"
              onClick={() => {
                setShowRateForm((v) => !v)
                setRateError('')
              }}
              className="text-xs font-medium text-primary hover:underline focus-ring"
            >
              {showRateForm ? 'Cancel' : '+ Add override'}
            </button>
          </div>

          {showRateForm && (
            <form onSubmit={handleAddRate} className="grid grid-cols-1 sm:grid-cols-3 gap-3 mb-4">
              <select required value={rateForm.course} onChange={(e) => setRateForm({ ...rateForm, course: e.target.value })} className="input">
                <option value="">Select course…</option>
                {availableCourses.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
              <input required type="number" step="0.01" min="0" placeholder="Rate per class (₹)" value={rateForm.rate_per_class} onChange={(e) => setRateForm({ ...rateForm, rate_per_class: e.target.value })} className="input" />
              <Button disabled={submitting} type="submit" variant="success">
                {submitting ? 'Saving…' : 'Save rate'}
              </Button>
              <Alert className="sm:col-span-3">{rateError}</Alert>
            </form>
          )}

          {trainer.course_rates.length > 0 ? (
            <ul className="space-y-2">
              {trainer.course_rates.map((r) => (
                <li key={r.id} className="flex items-center justify-between text-sm">
                  <span>{r.course_name} <span className="text-text-secondary">· ₹{r.rate_per_class}</span></span>
                  <span className="space-x-3">
                    <button onClick={() => openEditRate(r)} className="text-xs font-medium text-primary hover:underline focus-ring">
                      Edit
                    </button>
                    <button
                      disabled={deletingRateId === r.id}
                      onClick={() => {
                        setRateDeleteTarget(r.id)
                        setRateError('')
                      }}
                      className="text-xs font-medium text-error hover:underline disabled:opacity-60 focus-ring"
                    >
                      {deletingRateId === r.id ? 'Deleting…' : 'Delete'}
                    </button>
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-text-tertiary">No overrides — every course uses the default rate.</p>
          )}
        </div>
      </Modal>

      <Modal open={editingRateId != null} onClose={() => setEditingRateId(null)} title="Edit rate override">
        {(() => {
          const target = trainer.course_rates.find((r) => r.id === editingRateId)
          if (!target) return null
          return (
            <div className="space-y-3">
              <p className="text-sm text-text-secondary">{target.course_name}</p>
              <input
                type="number"
                step="0.01"
                min="0"
                autoFocus
                value={editingRateAmount}
                onChange={(e) => setEditingRateAmount(e.target.value)}
                className="input"
              />
              <Alert>{rateError}</Alert>
              <div className="flex justify-end gap-3">
                <Button type="button" variant="ghost" onClick={() => setEditingRateId(null)}>
                  Cancel
                </Button>
                <Button type="button" variant="success" disabled={submitting} onClick={() => handleSaveRateEdit(target.id)}>
                  {submitting ? 'Saving…' : 'Save'}
                </Button>
              </div>
            </div>
          )
        })()}
      </Modal>

      <h2 className="text-lg font-semibold text-navy mb-3">Weekly class schedule</h2>
      <Card className="p-0 overflow-x-auto mb-6">
        <WeeklyScheduleGrid enrollments={enrollments} demoClasses={demoClasses} />
      </Card>

      <h2 className="text-lg font-semibold text-navy mb-3">Payout history</h2>
      <Card className="p-0 mb-6">
        <div className="overflow-auto max-h-[28rem]">
        <table className="table">
          <thead className="table-head-row sticky top-0 z-10">
            <tr>
              <th className="table-head-cell">#</th>
              <th className="table-head-cell">Cycle</th>
              <th className="table-head-cell">Classes</th>
              <th className="table-head-cell">Amount</th>
              <th className="table-head-cell">Status</th>
            </tr>
          </thead>
          <tbody>
            {(() => { let payoutRowNum = 0; return (<>
            {openCycleRows.map((oc) => (
              <Fragment key={`${oc.cycle_start}-${oc.cycle_end}`}>
                {!oc.matchingPayout && (
                  <tr className="table-row bg-warning-tint/50">
                    <td className="table-cell text-text-tertiary">{++payoutRowNum}</td>
                    <td className="table-cell">{formatDateRange(oc.cycle_start, oc.cycle_end)}</td>
                    <td className="table-cell tabular-nums">
                      {oc.total_classes}
                      {oc.carried_forward_count > 0 && (
                        <div className="text-xs text-warning">
                          incl. ₹{oc.carried_forward_amount} from {oc.carried_forward_count} late-approved class{oc.carried_forward_count === 1 ? '' : 'es'}
                        </div>
                      )}
                    </td>
                    <td className="table-cell tabular-nums">
                      ₹{oc.total_amount}
                      {oc.carried_forward_count > 0 && (
                        <div className="text-xs text-warning">
                          incl. ₹{oc.carried_forward_amount} from {oc.carried_forward_count} late-approved class{oc.carried_forward_count === 1 ? '' : 'es'}
                        </div>
                      )}
                    </td>
                    <td className="table-cell"><Badge status="open" /></td>
                  </tr>
                )}
                {oc.additional && (
                  <tr className="table-row bg-warning-tint/50">
                    <td className="table-cell text-text-tertiary">{++payoutRowNum}</td>
                    <td className="table-cell">{formatDateRange(oc.cycle_start, oc.cycle_end)}</td>
                    <td className="table-cell tabular-nums">+{oc.additional.classes}</td>
                    <td className="table-cell tabular-nums">
                      +₹{oc.additional.amount}
                      <div className="text-xs text-warning">earned after the payout below was settled</div>
                    </td>
                    <td className="table-cell"><Badge status="open" /></td>
                  </tr>
                )}
              </Fragment>
            ))}
            {payouts.map((p) => (
              <tr key={p.id} className="table-row bg-white">
                <td className="table-cell text-text-tertiary">{++payoutRowNum}</td>
                <td className="table-cell">{formatDateRange(p.cycle_start, p.cycle_end)}</td>
                <td className="table-cell tabular-nums">{p.total_classes}</td>
                <td className="table-cell tabular-nums">
                  ₹{p.total_amount}
                  {Number(p.carried_forward_amount) > 0 && (
                    <div className="text-xs text-text-tertiary">(incl. ₹{p.carried_forward_amount} carried forward)</div>
                  )}
                </td>
                <td className="table-cell"><Badge status={p.paid_status} /></td>
              </tr>
            ))}
            </>) })()}
            {payouts.length === 0 && openCycles.length === 0 && (
              <tr><td colSpan={5} className="px-4 py-6 text-center text-text-tertiary">No payouts yet.</td></tr>
            )}
          </tbody>
        </table>
        </div>
      </Card>

      <h2 className="text-lg font-semibold text-navy mb-1">Recent attendance</h2>
      <p className="text-xs text-text-tertiary mb-3">Showing the current and last billing cycle only.</p>
      <Card className="p-0">
        <div className="overflow-auto max-h-[28rem]">
        <table className="table">
          <thead className="table-head-row sticky top-0 z-10">
            <tr>
              <th className="table-head-cell">#</th>
              <th className="table-head-cell">Date</th>
              <th className="table-head-cell">Student</th>
              <th className="table-head-cell">Course</th>
              <th className="table-head-cell">Topic</th>
              <th className="table-head-cell">Actions</th>
            </tr>
          </thead>
          <tbody>
            {visibleAttendance.map((a, i) => (
              <tr key={a.id} className="table-row bg-white">
                <td className="table-cell text-text-tertiary">{i + 1}</td>
                <td className="table-cell">{formatDate(a.date)}</td>
                <td className="table-cell">{a.student_name}</td>
                <td className="table-cell">{a.course_name}</td>
                <td className="table-cell text-text-secondary">{a.topic_covered || '—'}</td>
                <td className="table-cell whitespace-nowrap">
                  {a.in_closed_cycle ? (
                    <span className="text-xs text-text-secondary">Locked</span>
                  ) : (
                    <button onClick={() => openDeleteAttendance(a.id)} className="text-xs font-medium text-error hover:underline focus-ring">
                      Delete
                    </button>
                  )}
                </td>
              </tr>
            ))}
            {visibleAttendance.length === 0 && (
              <tr><td colSpan={6} className="px-4 py-6 text-center text-text-tertiary">No attendance in the current or last billing cycle.</td></tr>
            )}
          </tbody>
        </table>
        </div>
      </Card>

      <ConfirmDialog
        open={deletingAttendanceId != null}
        onClose={closeDeleteAttendance}
        onConfirm={confirmDeleteAttendance}
        title="Delete attendance record"
        message="Delete this attendance record? This cannot be undone."
        confirmLabel="Delete"
        busyLabel="Deleting…"
        danger
        busy={deletingAttendance}
        error={deleteAttendanceError}
      />

      <ConfirmDialog
        open={rateDeleteTarget != null}
        onClose={() => setRateDeleteTarget(null)}
        onConfirm={handleDeleteRate}
        title="Delete rate override"
        message="Delete this course rate override? This trainer will fall back to their default rate for that course."
        confirmLabel="Delete"
        busyLabel="Deleting…"
        danger
        busy={deletingRateId === rateDeleteTarget}
        error={rateError}
      />

      <ArchiveTrainerModal
        open={showArchiveModal}
        trainerId={trainer.id}
        trainerName={trainer.name}
        onClose={() => setShowArchiveModal(false)}
        onArchived={loadTrainer}
      />

      <ActiveStudentsModal
        open={showActiveStudents}
        onClose={() => setShowActiveStudents(false)}
        title={`${trainer.name} — active students`}
        rows={ongoingEnrollments.map((e) => ({
          id: e.id,
          studentId: e.student,
          studentName: e.student_name,
          courseName: e.course_name,
          classesCompleted: e.classes_completed,
          classesTotal: e.classes_total,
        }))}
      />
    </div>
  )
}
