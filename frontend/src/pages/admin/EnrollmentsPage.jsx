import { useCallback, useEffect, useState } from 'react'
import { Alert } from '../../components/Alert'
import { Badge } from '../../components/Badge'
import { Button } from '../../components/Button'
import { Card } from '../../components/Card'
import { ConfirmDialog } from '../../components/ConfirmDialog'
import { Modal } from '../../components/Modal'
import { SearchableSelect } from '../../components/SearchableSelect'
import { useApi } from '../../hooks/useApi'
import { usePaginatedList } from '../../hooks/usePaginatedList'
import { usePickerSearch } from '../../hooks/usePickerSearch'
import { formatDate, formatDateRange } from '../../utils/date'
import { DAY_OPTIONS, effectiveTimeForDay, formatScheduleBreakdown, formatTime } from '../../utils/schedule'

const PAYMENT_PLAN_OPTIONS = [
  { value: 'two_installments', label: 'Two installments (10th class)' },
  { value: 'three_installments', label: 'Three installments (6th, 18th class)' },
  { value: 'four_installments', label: 'Four installments (6th, 11th, 18th class)' },
]

// The class count whose worth is due upfront (before class 1) for each plan —
// mirrors the backend's PLAN_SCHEDULES first milestone. See upfront_payment_for()
// in enrollments/services.py, which computes the authoritative amount server-side.
const UPFRONT_MILESTONE = {
  two_installments: 10,
  three_installments: 6,
  four_installments: 6,
}

const EMPTY_FORM = {
  student: '', course: '', trainer: '', class_time: '', class_days: [], day_time_overrides: {},
  payment_type: '', discount_percent: '0', classes_total: '24',
  trainer_rate_per_class: '', client_rate_per_class: '',
}

// Mirrors Trainer.has_rate_for() — an explicit per-course override, or the trainer's
// default rate. Only pre-checks what's already loaded client-side; the backend
// (EnrollmentSerializer.validate()) remains the authoritative check either way.
function trainerHasRateForCourse(trainer, courseId) {
  if (!trainer || !courseId) return true
  const hasOverride = (trainer.course_rates || []).some((r) => String(r.course) === String(courseId))
  if (hasOverride) return true
  return trainer.default_rate_per_class != null
}

// A trainer with no qualified_courses set at all is unrestricted (see the model field
// comment on Trainer.qualified_courses) — only ever blocks once an admin has actually
// opted them into a specific course list.
function trainerIsQualifiedForCourse(trainer, courseId) {
  if (!trainer || !courseId) return true
  const qualified = trainer.qualified_courses || []
  if (qualified.length === 0) return true
  return qualified.some((c) => String(c) === String(courseId))
}

// Mirrors Trainer.shares_language_with() — either side having no languages set means
// unrestricted, so this only ever blocks once both the trainer and the student have an
// actual language list configured with no overlap between them.
function trainerSharesLanguageWithStudent(trainer, student) {
  if (!trainer || !student) return true
  const trainerLanguages = trainer.languages || []
  const studentLanguages = student.languages || []
  if (trainerLanguages.length === 0 || studentLanguages.length === 0) return true
  return trainerLanguages.some((l) => studentLanguages.some((sl) => String(sl) === String(l)))
}

// Mirrors Trainer.rate_for() / Client.rate_for(): an explicit per-course override, else
// the entity's own default/flat rate. Used only to pre-fill the enrollment form's rate
// fields — the backend recomputes the same default if the field is left blank.
function rateForCourse(entity, courseId) {
  if (!entity || !courseId) return null
  const override = (entity.course_rates || []).find((r) => String(r.course) === String(courseId))
  if (override) return override.rate_per_class
  return entity.default_rate_per_class ?? entity.rate_per_class ?? null
}

// Every class is assumed to run this long — mirrors CLASS_DURATION_MINUTES in
// enrollments/services.py.
const CLASS_DURATION_MINUTES = 60

function timeToMinutes(hhmm) {
  const [h, m] = hhmm.split(':').map(Number)
  return h * 60 + m
}

// Two CLASS_DURATION_MINUTES-long classes overlap if their start times are less
// than one class length apart — not just when they start at the exact same time
// (1:00 and 1:30 genuinely overlap for two 1-hour classes).
function timesOverlap(a, b) {
  return Math.abs(timeToMinutes(a) - timeToMinutes(b)) < CLASS_DURATION_MINUTES
}

const SORT_FIELDS = [
  { key: 'student', label: 'Student', options: [{ value: 'student_asc', label: 'A–Z' }, { value: 'student_desc', label: 'Z–A' }] },
  {
    key: 'progress',
    label: 'Progress',
    options: [{ value: 'progress_asc', label: 'Low to High' }, { value: 'progress_desc', label: 'High to Low' }],
  },
  {
    key: 'last_class',
    label: 'Last class',
    options: [{ value: 'last_class_desc', label: 'Most recent first' }, { value: 'last_class_asc', label: 'Oldest first' }],
  },
]
const SORT_OPTIONS = SORT_FIELDS.flatMap((f) => f.options.map((o) => ({ value: o.value, label: `${f.label} (${o.label})` })))

// Mirrors Enrollment.STATUS_CHOICES. Only Ongoing/Paused get their own tab above the
// table — Completed/Withdrawn are reached through this filter instead (see
// effectiveStatus below, which lets this take priority over the tab).
const STATUS_FILTER_OPTIONS = [
  { value: 'ongoing', label: 'Ongoing' },
  { value: 'paused', label: 'Paused' },
  { value: 'completed', label: 'Completed' },
  { value: 'withdrawn', label: 'Withdrawn' },
]

function compareEnrollments(a, b, sortBy) {
  switch (sortBy) {
    case 'student_desc':
      return b.student_name.localeCompare(a.student_name)
    case 'progress_asc':
    case 'progress_desc': {
      const pa = a.classes_total ? a.classes_completed / a.classes_total : null
      const pb = b.classes_total ? b.classes_completed / b.classes_total : null
      if (pa === null && pb === null) return a.student_name.localeCompare(b.student_name)
      if (pa === null) return 1
      if (pb === null) return -1
      const diff = sortBy === 'progress_asc' ? pa - pb : pb - pa
      return diff || a.student_name.localeCompare(b.student_name)
    }
    case 'last_class_asc':
    case 'last_class_desc': {
      if (!a.last_class_date && !b.last_class_date) return a.student_name.localeCompare(b.student_name)
      if (!a.last_class_date) return 1
      if (!b.last_class_date) return -1
      const diff = sortBy === 'last_class_asc'
        ? a.last_class_date.localeCompare(b.last_class_date)
        : b.last_class_date.localeCompare(a.last_class_date)
      return diff || a.student_name.localeCompare(b.student_name)
    }
    default:
      return a.student_name.localeCompare(b.student_name)
  }
}

// Mirrors find_schedule_conflict() in enrollments/services.py: resolves each
// *shared* day's effective time (a day_time_overrides entry if one exists for that
// day, else the flat classTime) and checks overlap per day — not one flat time check
// across the whole day set, since different days can now carry different times.
// Checks either the trainer's own ongoing enrollments or anything they're currently
// covering as a substitute. Only checks against enrollments/substitute assignments
// already loaded client-side — a best-effort pre-check, not a replacement for the
// backend's own check. Returns { enrollment, day } or null.
function findScheduleConflict(trainerId, classTime, classDays, dayTimeOverrides, enrollments, substituteAssignments, excludeEnrollmentId = null) {
  if (!trainerId || !classTime || classDays.length === 0) return null
  const requestedDays = new Set(classDays)
  const requestedTimeForDay = (day) => dayTimeOverrides?.[day] || classTime

  function conflictingDay(entry) {
    if (!entry.class_time) return null
    const sharedDays = (entry.class_days || '').split(',').filter((d) => requestedDays.has(d))
    for (const day of sharedDays) {
      const existingTime = effectiveTimeForDay(entry, day).slice(0, 5)
      if (timesOverlap(existingTime, requestedTimeForDay(day))) return day
    }
    return null
  }

  for (const e of enrollments) {
    if (String(e.trainer) !== String(trainerId) || e.status !== 'ongoing' || e.id === excludeEnrollmentId) continue
    const day = conflictingDay(e)
    if (day) return { enrollment: e, day }
  }

  for (const sa of substituteAssignments) {
    if (String(sa.substitute_trainer) !== String(trainerId)) continue
    const covered = enrollments.find((e) => e.id === sa.enrollment)
    if (!covered || covered.id === excludeEnrollmentId) continue
    const day = conflictingDay(covered)
    if (day) return { enrollment: covered, day }
  }
  return null
}

export default function EnrollmentsPage() {
  const api = useApi()
  const pickerSearch = usePickerSearch()
  // The "New enrollment" form's student/course/trainer pickers are async-search (see
  // SearchableSelect's loadOptions mode) rather than backed by a preloaded list, so the
  // full picked objects are captured here directly from each picker's onChange instead
  // of being looked up from an array — see rateForCourse()/trainerHasRateForCourse()
  // below, which only ever need the one currently-selected entity, not the whole list.
  const [selectedStudent, setSelectedStudent] = useState(null)
  const [selectedCourse, setSelectedCourse] = useState(null)
  const [selectedTrainer, setSelectedTrainer] = useState(null)
  // The B2B student's client — fetched by id (not searched) once a B2B student is
  // picked, since the student picker's own result already carries the client's id/name
  // but not its rate data.
  const [selectedClient, setSelectedClient] = useState(null)
  const [substituteAssignments, setSubstituteAssignments] = useState([])
  const [courses, setCourses] = useState([])
  const [search, setSearch] = useState('')
  const [debouncedSearch, setDebouncedSearch] = useState('')
  const [tab, setTab] = useState('ongoing')
  const [sortBy, setSortBy] = useState('student_asc')
  const [courseFilter, setCourseFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [trainerFilter, setTrainerFilter] = useState('')
  const [trainerFilterLabel, setTrainerFilterLabel] = useState('')
  const [clientFilter, setClientFilter] = useState('')
  const [clientFilterLabel, setClientFilterLabel] = useState('')
  const [filterPanelOpen, setFilterPanelOpen] = useState(false)
  const [sortFilterTab, setSortFilterTab] = useState('sort')
  const [showForm, setShowForm] = useState(false)
  const [form, setForm] = useState(EMPTY_FORM)
  const [error, setError] = useState('')
  // Separate from `error` (page-level: list-loading failures, shown in the banner under
  // the page heading) so a New Enrollment validation message doesn't also bleed into
  // that banner behind the modal — each modal on this page already has its own error
  // state (transferError, withdrawError, etc.); this form was the one still sharing it.
  const [createError, setCreateError] = useState('')
  const [submitting, setSubmitting] = useState(false)

  // Debounced so rapid typing doesn't fire a request per keystroke — the actual search
  // runs server-side (see EnrollmentViewSet.search_fields), so it always covers every
  // enrollment regardless of how many pages have been loaded.
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search), 300)
    return () => clearTimeout(timer)
  }, [search])

  // Trainer/client are filtered server-side (see EnrollmentViewSet.get_queryset) so they
  // apply across every enrollment, not just whatever page happens to be loaded — course
  // has no such backend param, so it's layered on client-side below instead, same as
  // the status tab.
  const enrollmentsParams = []
  if (debouncedSearch) enrollmentsParams.push(`search=${encodeURIComponent(debouncedSearch)}`)
  if (trainerFilter) enrollmentsParams.push(`trainer=${trainerFilter}`)
  if (clientFilter) enrollmentsParams.push(`client=${clientFilter}`)
  const enrollmentsPath = `/api/enrollments/${enrollmentsParams.length ? `?${enrollmentsParams.join('&')}` : ''}`
  const {
    items: enrollments, count: enrollmentCount, hasMore, loading, loadingMore,
    reload: loadEnrollments, loadMore, loadLess, page,
  } = usePaginatedList(enrollmentsPath)

  const loadSubstituteAssignments = useCallback(async () => {
    setSubstituteAssignments(await api('/api/substitute-assignments/'))
  }, [api])

  useEffect(() => {
    loadEnrollments().catch((err) => setError(err.message))
  }, [loadEnrollments])

  useEffect(() => {
    loadSubstituteAssignments().catch(() => {})
  }, [loadSubstituteAssignments])

  useEffect(() => {
    api('/api/courses/').then(setCourses).catch(() => {})
  }, [api])

  function toggleDay(code) {
    setForm((f) => {
      const selected = f.class_days.includes(code)
      // Deselecting a day drops any override set for it too — an override for a day
      // that's no longer part of the schedule has nothing to apply to.
      const { [code]: _dropped, ...remainingOverrides } = f.day_time_overrides
      return {
        ...f,
        class_days: selected ? f.class_days.filter((d) => d !== code) : [...f.class_days, code],
        day_time_overrides: selected ? remainingOverrides : f.day_time_overrides,
      }
    })
  }

  // Per-day override for one of the already-selected class_days — left blank, that day
  // just uses the form's main class_time (see format_schedule()'s "day absent from the
  // dict uses the default" convention on the backend).
  function setDayTimeOverride(code, value) {
    setForm((f) => {
      const next = { ...f.day_time_overrides }
      if (value) next[code] = value
      else delete next[code]
      return { ...f, day_time_overrides: next }
    })
  }

  const upfrontMilestone = UPFRONT_MILESTONE[form.payment_type]

  // Standard price = course rate x total classes. The admin only enters a discount
  // percentage (capped at 15%, enforced server-side too) — the discounted total and the
  // upfront amount are both derived from it. Mirrors total_amount_for_discount() /
  // upfront_payment_for() in enrollments/services.py.
  const formClassesTotal = Number(form.classes_total) || null
  const standardTotal =
    selectedCourse?.rate_per_class && formClassesTotal
      ? Number(selectedCourse.rate_per_class) * formClassesTotal
      : null
  const discountPercent = form.discount_percent === '' ? 0 : Number(form.discount_percent)
  const discountedTotal = standardTotal != null ? Math.round(standardTotal * (1 - discountPercent / 100) * 100) / 100 : null
  const upfrontPreview =
    discountedTotal != null && upfrontMilestone && formClassesTotal
      ? Math.round(upfrontMilestone * (discountedTotal / formClassesTotal))
      : null

  async function handleSubmit(e) {
    e.preventDefault()
    if (form.class_days.length === 0) {
      setCreateError('Select at least one class day.')
      return
    }

    if (selectedTrainer && selectedCourse && !trainerHasRateForCourse(selectedTrainer, selectedCourse.id)) {
      setCreateError(
        `${selectedTrainer.name} has no rate set for ${selectedCourse.name} — set a default rate or add a course override first.`
      )
      return
    }

    if (selectedTrainer && selectedCourse && !trainerIsQualifiedForCourse(selectedTrainer, selectedCourse.id)) {
      setCreateError(`${selectedTrainer.name} is not listed as qualified to teach ${selectedCourse.name}.`)
      return
    }

    if (selectedTrainer && selectedStudent && !trainerSharesLanguageWithStudent(selectedTrainer, selectedStudent)) {
      setCreateError(`${selectedTrainer.name} does not share a language with ${selectedStudent.name}.`)
      return
    }

    const conflict = findScheduleConflict(
      form.trainer, form.class_time, form.class_days, form.day_time_overrides, enrollments, substituteAssignments,
    )
    if (selectedTrainer && conflict) {
      const conflictTime = effectiveTimeForDay(conflict.enrollment, conflict.day)
      setCreateError(
        `${selectedTrainer.name} already has a class ${DAY_OPTIONS.find((d) => d.code === conflict.day)?.label} at `
        + `${formatTime(conflictTime)} — ${conflict.enrollment.student_name} (${conflict.enrollment.course_name}). `
        + 'Choose a different time or trainer.'
      )
      return
    }

    if (selectedStudent?.source_type === 'B2C' && selectedCourse && !selectedCourse.rate_per_class) {
      setCreateError(`${selectedCourse.name} has no B2C rate set — set one on the Courses page first.`)
      return
    }

    setSubmitting(true)
    setCreateError('')
    try {
      await api('/api/enrollments/', {
        method: 'POST',
        body: {
          student: Number(form.student),
          course: Number(form.course),
          trainer: Number(form.trainer),
          class_time: form.class_time,
          class_days: form.class_days.join(','),
          day_time_overrides: form.day_time_overrides,
          classes_total: Number(form.classes_total) || 24,
          ...(form.trainer_rate_per_class !== '' ? { trainer_rate_per_class: form.trainer_rate_per_class } : {}),
          ...(selectedStudent?.source_type === 'B2B' && form.client_rate_per_class !== '' ? {
            client_rate_per_class: form.client_rate_per_class,
          } : {}),
          ...(selectedStudent?.source_type === 'B2C' ? {
            payment_type: form.payment_type,
            discount_percent: form.discount_percent || '0',
          } : {}),
        },
      })
      setForm(EMPTY_FORM)
      setSelectedStudent(null)
      setSelectedCourse(null)
      setSelectedTrainer(null)
      setSelectedClient(null)
      setShowForm(false)
      await loadEnrollments()
    } catch (err) {
      setCreateError(err.message)
    } finally {
      setSubmitting(false)
    }
  }

  const [transferId, setTransferId] = useState(null)
  const [transferTrainer, setTransferTrainer] = useState('')
  const [transferring, setTransferring] = useState(false)
  const [transferError, setTransferError] = useState('')

  function openTransfer(enrollmentId) {
    closeEditSchedule()
    closeWithdraw()
    closeSubstitute()
    closePause()
    closeResume()
    closeEditResumeDate()
    setTransferId(enrollmentId)
    setTransferTrainer('')
    setTransferError('')
  }

  function closeTransfer() {
    setTransferId(null)
    setTransferTrainer('')
    setTransferError('')
  }

  async function handleTransfer(enrollmentId) {
    setTransferring(true)
    setTransferError('')
    try {
      await api(`/api/enrollments/${enrollmentId}/transfer/`, {
        method: 'POST',
        body: { trainer: Number(transferTrainer) },
      })
      closeTransfer()
      await loadEnrollments()
    } catch (err) {
      setTransferError(err.message)
    } finally {
      setTransferring(false)
    }
  }

  const [withdrawId, setWithdrawId] = useState(null)
  const [withdrawRefundAmount, setWithdrawRefundAmount] = useState('')
  const [withdrawRefundNote, setWithdrawRefundNote] = useState('')
  const [withdrawing, setWithdrawing] = useState(false)
  const [withdrawError, setWithdrawError] = useState('')

  function openWithdraw(enrollmentId) {
    closeTransfer()
    closeEditSchedule()
    closeSubstitute()
    closePause()
    closeResume()
    closeEditResumeDate()
    setWithdrawId(enrollmentId)
    setWithdrawRefundAmount('')
    setWithdrawRefundNote('')
    setWithdrawError('')
  }

  function closeWithdraw() {
    setWithdrawId(null)
    setWithdrawRefundAmount('')
    setWithdrawRefundNote('')
    setWithdrawError('')
  }

  async function handleWithdraw(enrollmentId) {
    setWithdrawing(true)
    setWithdrawError('')
    try {
      await api(`/api/enrollments/${enrollmentId}/withdraw/`, {
        method: 'POST',
        body: {
          ...(withdrawRefundAmount ? { refund_amount: withdrawRefundAmount } : {}),
          refund_note: withdrawRefundNote,
        },
      })
      closeWithdraw()
      await loadEnrollments()
    } catch (err) {
      setWithdrawError(err.message)
    } finally {
      setWithdrawing(false)
    }
  }

  const [pauseId, setPauseId] = useState(null)
  const [pauseDate, setPauseDate] = useState('')
  const [pauseReason, setPauseReason] = useState('')
  const [pausing, setPausing] = useState(false)
  const [pauseError, setPauseError] = useState('')

  function openPause(enrollmentId) {
    closeTransfer()
    closeEditSchedule()
    closeWithdraw()
    closeSubstitute()
    closeEditResumeDate()
    setPauseId(enrollmentId)
    setPauseDate(new Date().toISOString().slice(0, 10))
    setPauseReason('')
    setPauseError('')
  }

  function closePause() {
    setPauseId(null)
    setPauseDate('')
    setPauseReason('')
    setPauseError('')
  }

  async function handlePause(enrollmentId) {
    setPausing(true)
    setPauseError('')
    try {
      await api(`/api/enrollments/${enrollmentId}/pause/`, {
        method: 'POST',
        body: { start_date: pauseDate, reason: pauseReason },
      })
      closePause()
      await loadEnrollments()
    } catch (err) {
      setPauseError(err.message)
    } finally {
      setPausing(false)
    }
  }

  const [resumeId, setResumeId] = useState(null)
  const [resumeDate, setResumeDate] = useState('')
  const [resuming, setResuming] = useState(false)
  const [resumeError, setResumeError] = useState('')

  function openResume(enrollmentId) {
    closeTransfer()
    closeEditSchedule()
    closeWithdraw()
    closeSubstitute()
    closeEditResumeDate()
    setResumeId(enrollmentId)
    setResumeDate(new Date().toISOString().slice(0, 10))
    setResumeError('')
  }

  function closeResume() {
    setResumeId(null)
    setResumeDate('')
    setResumeError('')
  }

  async function handleResume(enrollmentId) {
    setResuming(true)
    setResumeError('')
    try {
      await api(`/api/enrollments/${enrollmentId}/resume/`, {
        method: 'POST',
        body: { resume_date: resumeDate },
      })
      closeResume()
      await loadEnrollments()
    } catch (err) {
      setResumeError(err.message)
    } finally {
      setResuming(false)
    }
  }

  // Corrects a previously-set resume date — e.g. an admin meant the 20th but typed
  // the 25th, and the days in between are now permanently unmarkable (see
  // enrollment_blocked_for_date()) unless this gets fixed. Only relevant once an
  // enrollment has been paused and resumed at least once — see last_resume_date on
  // EnrollmentSerializer.
  const [editResumeDateId, setEditResumeDateId] = useState(null)
  const [editResumeDateValue, setEditResumeDateValue] = useState('')
  const [editingResumeDate, setEditingResumeDate] = useState(false)
  const [editResumeDateError, setEditResumeDateError] = useState('')

  function openEditResumeDate(enrollment) {
    closeTransfer()
    closeEditSchedule()
    closeWithdraw()
    closeSubstitute()
    closePause()
    closeResume()
    setEditResumeDateId(enrollment.id)
    setEditResumeDateValue(enrollment.last_resume_date || '')
    setEditResumeDateError('')
  }

  function closeEditResumeDate() {
    setEditResumeDateId(null)
    setEditResumeDateValue('')
    setEditResumeDateError('')
  }

  async function handleEditResumeDate(enrollmentId) {
    setEditingResumeDate(true)
    setEditResumeDateError('')
    try {
      await api(`/api/enrollments/${enrollmentId}/edit-resume-date/`, {
        method: 'POST',
        body: { resume_date: editResumeDateValue },
      })
      closeEditResumeDate()
      await loadEnrollments()
    } catch (err) {
      setEditResumeDateError(err.message)
    } finally {
      setEditingResumeDate(false)
    }
  }

  const [substituteId, setSubstituteId] = useState(null)
  const [substituteTrainer, setSubstituteTrainer] = useState('')
  const [substituteStart, setSubstituteStart] = useState('')
  const [substituteEnd, setSubstituteEnd] = useState('')
  const [assigningSubstitute, setAssigningSubstitute] = useState(false)
  const [substituteError, setSubstituteError] = useState('')
  const [cancellingSubstituteId, setCancellingSubstituteId] = useState(null)

  function openSubstitute(enrollmentId) {
    closeTransfer()
    closeEditSchedule()
    closeWithdraw()
    closePause()
    closeResume()
    closeEditResumeDate()
    setSubstituteId(enrollmentId)
    setSubstituteTrainer('')
    setSubstituteStart('')
    setSubstituteEnd('')
    setSubstituteError('')
  }

  function closeSubstitute() {
    setSubstituteId(null)
    setSubstituteTrainer('')
    setSubstituteStart('')
    setSubstituteEnd('')
    setSubstituteError('')
  }

  async function handleAssignSubstitute(enrollmentId) {
    setAssigningSubstitute(true)
    setSubstituteError('')
    try {
      await api(`/api/enrollments/${enrollmentId}/assign_substitute/`, {
        method: 'POST',
        body: { trainer: Number(substituteTrainer), start_date: substituteStart, end_date: substituteEnd },
      })
      closeSubstitute()
      await loadSubstituteAssignments()
    } catch (err) {
      setSubstituteError(err.message)
    } finally {
      setAssigningSubstitute(false)
    }
  }

  const [cancelSubstituteTarget, setCancelSubstituteTarget] = useState(null)

  async function handleCancelSubstitute() {
    const assignmentId = cancelSubstituteTarget
    setCancellingSubstituteId(assignmentId)
    try {
      await api(`/api/substitute-assignments/${assignmentId}/`, { method: 'DELETE' })
      setCancelSubstituteTarget(null)
      await loadSubstituteAssignments()
    } catch (err) {
      setError(err.message)
    } finally {
      setCancellingSubstituteId(null)
    }
  }

  const [editId, setEditId] = useState(null)
  const [editCourse, setEditCourse] = useState('')
  const [editClassTime, setEditClassTime] = useState('')
  const [editClassDays, setEditClassDays] = useState([])
  const [editDayTimeOverrides, setEditDayTimeOverrides] = useState({})
  const [editClassesTotal, setEditClassesTotal] = useState('')
  const [editStartDate, setEditStartDate] = useState('')
  const [editTrainerRate, setEditTrainerRate] = useState('')
  const [editClientRate, setEditClientRate] = useState('')
  // Full Trainer/Client objects (with course_rates) for the enrollment being edited —
  // fetched on open so switching Course (only possible pre-enrollment, i.e.
  // classes_completed === 0) can re-suggest that course's rate/override the same way
  // the New enrollment form does. Without these, only the id is known and the rate
  // fields would keep showing the old course's rate after switching.
  const [editTrainer, setEditTrainer] = useState(null)
  const [editClient, setEditClient] = useState(null)
  const [editSaving, setEditSaving] = useState(false)
  const [editError, setEditError] = useState('')

  async function openEditSchedule(enrollment) {
    closeTransfer()
    closeWithdraw()
    closeSubstitute()
    closePause()
    closeResume()
    closeEditResumeDate()
    setEditId(enrollment.id)
    setEditCourse(String(enrollment.course))
    setEditClassTime((enrollment.class_time || '').slice(0, 5))
    setEditClassDays((enrollment.class_days || '').split(',').filter(Boolean))
    setEditDayTimeOverrides(
      Object.fromEntries(Object.entries(enrollment.day_time_overrides || {}).map(([d, t]) => [d, t.slice(0, 5)]))
    )
    setEditClassesTotal(String(enrollment.classes_total))
    setEditStartDate(enrollment.start_date || '')
    setEditTrainerRate(enrollment.trainer_rate_per_class != null ? String(enrollment.trainer_rate_per_class) : '')
    setEditClientRate(enrollment.client_rate_per_class != null ? String(enrollment.client_rate_per_class) : '')
    setEditTrainer(null)
    setEditClient(null)
    setEditError('')

    const trainerPromise = api(`/api/trainers/${enrollment.trainer}/`).catch(() => null)
    const clientPromise = enrollment.student_source_type === 'B2B'
      ? api(`/api/students/${enrollment.student}/`)
          .then((s) => (s.client ? api(`/api/clients/${s.client}/`) : null))
          .catch(() => null)
      : Promise.resolve(null)
    const [trainer, client] = await Promise.all([trainerPromise, clientPromise])
    setEditTrainer(trainer)
    setEditClient(client)
    // No stored override (e.g. a freshly-transferred enrollment — see
    // EnrollmentViewSet.transfer(), which clears it so the new trainer's own rate
    // applies) — show that live rate instead of leaving the field blank, same as the
    // New Enrollment form already does when a trainer/course is picked there.
    if (enrollment.trainer_rate_per_class == null && trainer) {
      setEditTrainerRate(String(rateForCourse(trainer, enrollment.course) ?? ''))
    }
    if (enrollment.client_rate_per_class == null && client) {
      setEditClientRate(String(rateForCourse(client, enrollment.course) ?? ''))
    }
  }

  function closeEditSchedule() {
    setEditId(null)
    setEditCourse('')
    setEditClassTime('')
    setEditClassDays([])
    setEditDayTimeOverrides({})
    setEditClassesTotal('')
    setEditStartDate('')
    setEditTrainerRate('')
    setEditClientRate('')
    setEditTrainer(null)
    setEditClient(null)
    setEditError('')
  }

  function handleEditCourseChange(v) {
    setEditCourse(v)
    if (editTrainer) setEditTrainerRate(String(rateForCourse(editTrainer, v) ?? ''))
    if (editClient) setEditClientRate(String(rateForCourse(editClient, v) ?? ''))
  }

  function toggleEditDay(code) {
    setEditClassDays((days) => (days.includes(code) ? days.filter((d) => d !== code) : [...days, code]))
    // Deselecting a day drops any override set for it too — same cleanup as toggleDay()
    // on the New Enrollment form.
    setEditDayTimeOverrides((overrides) => {
      if (!(code in overrides)) return overrides
      const { [code]: _dropped, ...rest } = overrides
      return rest
    })
  }

  function setEditDayTimeOverride(code, value) {
    setEditDayTimeOverrides((overrides) => {
      const next = { ...overrides }
      if (value) next[code] = value
      else delete next[code]
      return next
    })
  }

  async function handleEditSchedule(enrollmentId) {
    if (editClassDays.length === 0) {
      setEditError('Select at least one class day.')
      return
    }
    setEditSaving(true)
    setEditError('')
    try {
      await api(`/api/enrollments/${enrollmentId}/`, {
        method: 'PATCH',
        body: {
          course: Number(editCourse),
          class_time: editClassTime,
          class_days: editClassDays.join(','),
          day_time_overrides: editDayTimeOverrides,
          classes_total: Number(editClassesTotal),
          start_date: editStartDate,
          ...(editTrainerRate !== '' ? { trainer_rate_per_class: editTrainerRate } : {}),
          ...(editingEnrollment?.student_source_type === 'B2B' && editClientRate !== '' ? { client_rate_per_class: editClientRate } : {}),
        },
      })
      closeEditSchedule()
      await loadEnrollments()
    } catch (err) {
      setEditError(err.message)
    } finally {
      setEditSaving(false)
    }
  }

  const nextBatchNumber =
    form.student && form.course
      ? enrollments.filter((e) => String(e.student) === form.student && String(e.course) === form.course).length + 1
      : null

  // Soft warning only — a student intentionally repeating/retaking a course in a new
  // batch is valid, so this doesn't block submission, just flags the likely-accidental
  // case (e.g. a double-click or re-submit) before it happens.
  const duplicateOngoingEnrollment =
    form.student && form.course
      ? enrollments.find(
          (e) => String(e.student) === form.student && String(e.course) === form.course
            && (e.status === 'ongoing' || e.status === 'paused')
        )
      : null

  const editingEnrollment = enrollments.find((en) => en.id === editId)
  const transferEnrollment = enrollments.find((en) => en.id === transferId)
  const substituteEnrollment = enrollments.find((en) => en.id === substituteId)
  const withdrawEnrollment = enrollments.find((en) => en.id === withdrawId)

  // Only Ongoing/Paused have their own tab now — Completed/Withdrawn are reached via
  // the Status filter instead, which is why it takes priority over the tab here rather
  // than being ANDed with it (ANDing would make picking "Completed" from the filter
  // while the Ongoing tab is active always show zero rows).
  const effectiveStatus = statusFilter || tab

  // Search/trainer/client are already applied server-side (see enrollmentsPath above) —
  // this only layers the status and course filter on top of the already-matching
  // results, then sorts (the API itself orders by -start_date, which reads as arbitrary
  // here — see EnrollmentViewSet.get_queryset).
  const filteredEnrollments = enrollments
    .filter((e) => e.status === effectiveStatus && (!courseFilter || String(e.course) === courseFilter))
    .sort((a, b) => compareEnrollments(a, b, sortBy))

  const filterChips = []
  if (courseFilter) {
    filterChips.push({
      key: 'course',
      label: `Course: ${courses.find((c) => String(c.id) === courseFilter)?.name || courseFilter}`,
      clear: () => setCourseFilter(''),
    })
  }
  if (statusFilter) {
    filterChips.push({
      key: 'status',
      label: `Status: ${STATUS_FILTER_OPTIONS.find((o) => o.value === statusFilter)?.label || statusFilter}`,
      clear: () => setStatusFilter(''),
    })
  }
  if (trainerFilter) filterChips.push({ key: 'trainer', label: `Trainer: ${trainerFilterLabel}`, clear: () => { setTrainerFilter(''); setTrainerFilterLabel('') } })
  if (clientFilter) filterChips.push({ key: 'client', label: `Client: ${clientFilterLabel}`, clear: () => { setClientFilter(''); setClientFilterLabel('') } })
  if (sortBy !== 'student_asc') {
    filterChips.push({ key: 'sort', label: `Sort: ${SORT_OPTIONS.find((o) => o.value === sortBy).label}`, clear: () => setSortBy('student_asc') })
  }

  function clearAllFilters() {
    setCourseFilter('')
    setStatusFilter('')
    setTrainerFilter('')
    setTrainerFilterLabel('')
    setClientFilter('')
    setClientFilterLabel('')
    setSortBy('student_asc')
  }
  // Actions only ever render for ongoing/paused/completed rows (see the Actions <td>
  // below) — filtered to Withdrawn (via the Status filter, since there's no tab for it
  // anymore) every row fails that check, so the column would be entirely empty. Drop it
  // there instead of showing a header with nothing under it.
  const hasEnrollmentActions = filteredEnrollments.some(
    (e) => e.status === 'ongoing' || e.status === 'paused' || e.status === 'completed'
  )
  const enrollmentColumnCount = 9 + (hasEnrollmentActions ? 1 : 0)

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-2xl font-semibold text-navy">Enrollments</h1>
        <Button onClick={() => { setShowForm(true); setCreateError('') }}>+ New enrollment</Button>
      </div>

      <Alert className="mb-4">{error}</Alert>

      <Modal open={showForm} onClose={() => { setShowForm(false); setCreateError('') }} title="New enrollment" maxWidthClass="max-w-2xl">
        <form onSubmit={handleSubmit} className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <SearchableSelect
              required
              placeholder="Search student…"
              value={form.student}
              selectedLabel={selectedStudent ? `${selectedStudent.name} (${selectedStudent.student_id})` : undefined}
              onChange={(v, student) => {
                setSelectedStudent(student)
                setSelectedClient(null)
                setForm((f) => ({
                  ...f,
                  student: v,
                  payment_type: '',
                  discount_percent: '0',
                  client_rate_per_class: '',
                }))
                // The student picker's own result already has the client's id/name, but
                // not its rate data — fetched by id (not searched) so rateForCourse()
                // below has what it needs.
                if (student?.source_type === 'B2B' && student.client) {
                  api(`/api/clients/${student.client}/`)
                    .then((client) => {
                      setSelectedClient(client)
                      setForm((f) => ({ ...f, client_rate_per_class: String(rateForCourse(client, f.course) ?? '') }))
                    })
                    .catch(() => {})
                }
              }}
              loadOptions={pickerSearch.students}
            />
            <SearchableSelect
              required
              placeholder="Search course…"
              value={form.course}
              selectedLabel={selectedCourse?.name}
              onChange={(v, course) => {
                // Default the batch count to this course's standard length — nothing
                // tied these together before, so "Batch count" silently stayed at
                // EMPTY_FORM's hardcoded 24 regardless of which course was picked,
                // which also fed the B2C total-price preview below with the wrong
                // class count for any course whose real length isn't 24. Still
                // editable afterward for a genuinely partial/extended batch. Trainer
                // rate/class and (for B2B) client rate/class are re-suggested the same
                // way — still editable afterward too.
                setSelectedCourse(course)
                setForm((f) => ({
                  ...f,
                  course: v,
                  classes_total: course ? String(course.total_classes) : f.classes_total,
                  trainer_rate_per_class: selectedTrainer ? String(rateForCourse(selectedTrainer, v) ?? '') : f.trainer_rate_per_class,
                  client_rate_per_class: selectedClient ? String(rateForCourse(selectedClient, v) ?? '') : f.client_rate_per_class,
                }))
              }}
              loadOptions={pickerSearch.courses}
            />
            <SearchableSelect
              required
              placeholder="Search trainer…"
              value={form.trainer}
              selectedLabel={selectedTrainer?.name}
              onChange={(v, trainer) => {
                setSelectedTrainer(trainer)
                setForm((f) => ({
                  ...f,
                  trainer: v,
                  trainer_rate_per_class: trainer ? String(rateForCourse(trainer, f.course) ?? '') : f.trainer_rate_per_class,
                }))
              }}
              loadOptions={(q) => pickerSearch.trainers(q, { course: selectedCourse?.id, student: form.student })}
            />
            <input
              required
              type="time"
              value={form.class_time}
              onChange={(e) => setForm({ ...form, class_time: e.target.value })}
              className="input"
            />
            <div>
              <label className="block text-xs text-text-secondary mb-1">Batch count (total classes)</label>
              <input
                required
                type="number"
                min="1"
                placeholder="Batch count"
                value={form.classes_total}
                onChange={(e) => setForm({ ...form, classes_total: e.target.value })}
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
                value={form.trainer_rate_per_class}
                onChange={(e) => setForm({ ...form, trainer_rate_per_class: e.target.value })}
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
                    variant={form.class_days.includes(d.code) ? 'primary' : 'secondary'}
                    onClick={() => toggleDay(d.code)}
                  >
                    {d.label}
                  </Button>
                ))}
              </div>
            </div>
            {form.class_days.length > 0 && (
              <div className="sm:col-span-2">
                <p className="text-sm text-text-secondary mb-1">Per-day time (optional)</p>
                <p className="text-xs text-text-tertiary mb-2">
                  Leave a day blank to use the class time above — only fill one in if that day runs at a different time.
                </p>
                <div className="grid grid-cols-2 gap-2">
                  {DAY_OPTIONS.filter((d) => form.class_days.includes(d.code)).map((d) => (
                    <div key={d.code} className="flex items-center gap-2">
                      <span className="text-xs text-text-secondary w-10 shrink-0">{d.label}</span>
                      <input
                        type="time"
                        placeholder={form.class_time}
                        value={form.day_time_overrides[d.code] || ''}
                        onChange={(e) => setDayTimeOverride(d.code, e.target.value)}
                        className="input flex-1 min-w-0"
                      />
                    </div>
                  ))}
                </div>
              </div>
            )}
            {selectedStudent?.source_type === 'B2B' && (
              <>
                <div className="self-start">
                  <label className="block text-xs text-text-secondary mb-1">Client</label>
                  <div className="input bg-surface-sunken font-medium text-navy">
                    {selectedStudent.client_name || '— no client set on this student'}
                  </div>
                </div>
                <div>
                  <label className="block text-xs text-text-secondary mb-1">Client rate/class (₹)</label>
                  <input
                    type="number"
                    min="0"
                    step="0.01"
                    placeholder="Client rate/class"
                    value={form.client_rate_per_class}
                    onChange={(e) => setForm({ ...form, client_rate_per_class: e.target.value })}
                    className="input"
                  />
                </div>
              </>
            )}
            {selectedStudent?.source_type === 'B2C' && (
              <>
                <div className="self-start">
                  <label className="block text-xs text-text-secondary mb-1">Payment plan</label>
                  <select
                    required
                    value={form.payment_type}
                    onChange={(e) => setForm({ ...form, payment_type: e.target.value })}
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
                    {selectedCourse?.rate_per_class ? `₹${selectedCourse.rate_per_class}/class` : '— select a course first'}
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
                    value={form.discount_percent}
                    onChange={(e) => setForm({ ...form, discount_percent: e.target.value })}
                    className="input"
                  />
                  {standardTotal != null && (
                    <p className="text-xs text-text-tertiary mt-1">
                      Standard total ₹{standardTotal} → after {discountPercent || 0}% off: ₹{discountedTotal} (max 15% discount)
                    </p>
                  )}
                </div>
                <div className="self-start">
                  <label className="block text-xs text-text-secondary mb-1">Due before class 1</label>
                  <div className="input bg-surface-sunken font-medium text-navy">
                    {upfrontPreview != null ? `₹${upfrontPreview}` : '—'}
                  </div>
                </div>
                {form.payment_type && (
                  <p className="sm:col-span-2 text-xs text-text-tertiary -mt-2">
                    Upfront amount = {upfrontMilestone} classes × this plan's effective rate (discounted total ÷ total
                    classes), rounded to the nearest rupee.
                  </p>
                )}
              </>
            )}
            {nextBatchNumber && (
              <p className="sm:col-span-2 text-sm text-text-secondary">
                This will be created as <strong>Batch {nextBatchNumber}</strong> for this student + course.
              </p>
            )}
            {duplicateOngoingEnrollment && (
              <Alert variant="warning" className="sm:col-span-2">
                Heads up — {duplicateOngoingEnrollment.student_name} already has an {duplicateOngoingEnrollment.status} enrollment
                in this course (Batch {duplicateOngoingEnrollment.batch_number}, with {duplicateOngoingEnrollment.trainer_name}). If
                this is a mistake (e.g. a double submit), cancel and check the Enrollments list first.
              </Alert>
            )}
            <Alert className="sm:col-span-2">{createError}</Alert>
            <div className="sm:col-span-2 flex justify-end gap-3">
              <Button type="button" variant="ghost" onClick={() => { setShowForm(false); setCreateError('') }}>
                Cancel
              </Button>
              <Button type="submit" variant="success" disabled={submitting}>
                {submitting ? 'Saving…' : 'Create enrollment'}
              </Button>
            </div>
        </form>
      </Modal>

      <Modal open={editId != null} onClose={closeEditSchedule} title="Edit schedule">
        <div className="space-y-3">
          <div>
            <label className="block text-xs text-text-secondary mb-1">Course</label>
            {editingEnrollment?.classes_completed === 0 ? (
              <SearchableSelect
                placeholder="Search course…"
                value={editCourse}
                selectedLabel={editingEnrollment?.course_name}
                onChange={handleEditCourseChange}
                loadOptions={pickerSearch.courses}
              />
            ) : (
              <p className="text-sm text-text-secondary">
                {editingEnrollment?.course_name} <span className="text-xs text-text-tertiary">— can't be changed once classes have started.</span>
              </p>
            )}
          </div>
          <div>
            <label className="block text-xs text-text-secondary mb-1">Class time</label>
            <input type="time" value={editClassTime} onChange={(ev) => setEditClassTime(ev.target.value)} className="input" />
          </div>
          <div>
            <label className="block text-xs text-text-secondary mb-1">Batch count (total classes)</label>
            <input
              type="number"
              min={editingEnrollment?.classes_completed || 1}
              value={editClassesTotal}
              onChange={(ev) => setEditClassesTotal(ev.target.value)}
              className="input"
            />
            {editingEnrollment?.classes_completed > 0 && (
              <p className="text-xs text-text-tertiary mt-1">
                Can't be less than the {editingEnrollment.classes_completed} classes already completed.
              </p>
            )}
          </div>
          <div>
            <label className="block text-xs text-text-secondary mb-1">Class days</label>
            <div className="flex flex-wrap gap-2">
              {DAY_OPTIONS.map((d) => (
                <Button
                  key={d.code}
                  type="button"
                  size="sm"
                  variant={editClassDays.includes(d.code) ? 'primary' : 'secondary'}
                  onClick={() => toggleEditDay(d.code)}
                >
                  {d.label}
                </Button>
              ))}
            </div>
          </div>
          {editClassDays.length > 0 && (
            <div>
              <label className="block text-xs text-text-secondary mb-1">Per-day time (optional)</label>
              <p className="text-xs text-text-tertiary mb-2">
                Leave a day blank to use the class time above — only fill one in if that day runs at a different time.
              </p>
              <div className="grid grid-cols-2 gap-2">
                {DAY_OPTIONS.filter((d) => editClassDays.includes(d.code)).map((d) => (
                  <div key={d.code} className="flex items-center gap-2">
                    <span className="text-xs text-text-secondary w-10 shrink-0">{d.label}</span>
                    <input
                      type="time"
                      placeholder={editClassTime}
                      value={editDayTimeOverrides[d.code] || ''}
                      onChange={(ev) => setEditDayTimeOverride(d.code, ev.target.value)}
                      className="input flex-1 min-w-0"
                    />
                  </div>
                ))}
              </div>
            </div>
          )}
          <div className="pt-2 border-t border-gray-100">
            <label className="block text-xs text-text-secondary mb-1">Start date</label>
            <input type="date" value={editStartDate} onChange={(ev) => setEditStartDate(ev.target.value)} className="input" />
            <p className="text-xs text-text-tertiary mt-1">
              Defaults to the day the enrollment was created — correct this if classes actually started earlier
              (e.g. entered into the system after the fact). Shows on the completion certificate.
            </p>
          </div>
          <div className="pt-2 border-t border-gray-100">
            <p className="text-xs text-text-secondary mb-2">
              Rate correction — for fixing a mistyped rate. Only affects still-open billing cycles; already-closed
              cycles' payouts/invoices are frozen and won't be recalculated.
            </p>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-xs text-text-secondary mb-1">Trainer rate (₹/class)</label>
                <input
                  type="number" step="0.01" min="0"
                  value={editTrainerRate}
                  onChange={(ev) => setEditTrainerRate(ev.target.value)}
                  className="input"
                />
              </div>
              {editingEnrollment?.student_source_type === 'B2B' && (
                <div>
                  <label className="block text-xs text-text-secondary mb-1">Client rate (₹/class)</label>
                  <input
                    type="number" step="0.01" min="0"
                    value={editClientRate}
                    onChange={(ev) => setEditClientRate(ev.target.value)}
                    className="input"
                  />
                </div>
              )}
            </div>
          </div>
          <Alert>{editError}</Alert>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={closeEditSchedule}>
              Cancel
            </Button>
            <Button variant="success" disabled={editSaving} onClick={() => handleEditSchedule(editId)}>
              {editSaving ? 'Saving…' : 'Save'}
            </Button>
          </div>
        </div>
      </Modal>

      <Modal open={transferId != null} onClose={closeTransfer} title="Transfer enrollment">
        <div className="space-y-3">
          <p className="text-sm text-text-secondary">
            Move <strong>{transferEnrollment?.student_name}</strong>'s {transferEnrollment?.course_name} enrollment to a different trainer.
          </p>
          <SearchableSelect
            placeholder="Search trainer…"
            value={transferTrainer}
            onChange={setTransferTrainer}
            loadOptions={(q) =>
              pickerSearch.trainers(q, { course: transferEnrollment?.course, student: transferEnrollment?.student })
                .then((ts) => ts.filter((t) => t.id !== transferEnrollment?.trainer))
            }
          />
          <Alert>{transferError}</Alert>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={closeTransfer}>
              Cancel
            </Button>
            <Button variant="success" disabled={!transferTrainer || transferring} onClick={() => handleTransfer(transferId)}>
              {transferring ? 'Transferring…' : 'Confirm'}
            </Button>
          </div>
        </div>
      </Modal>

      <Modal open={substituteId != null} onClose={closeSubstitute} title="Assign substitute">
        <div className="space-y-3">
          <p className="text-sm text-text-secondary">
            Temporary coverage for <strong>{substituteEnrollment?.student_name}</strong>'s {substituteEnrollment?.course_name} classes.
          </p>
          <SearchableSelect
            placeholder="Search substitute trainer…"
            value={substituteTrainer}
            onChange={setSubstituteTrainer}
            loadOptions={(q) =>
              pickerSearch.trainers(q, { course: substituteEnrollment?.course, student: substituteEnrollment?.student })
                .then((ts) => ts.filter((t) => t.id !== substituteEnrollment?.trainer))
            }
          />
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-xs text-text-secondary mb-1">Start date</label>
              <input type="date" value={substituteStart} onChange={(ev) => setSubstituteStart(ev.target.value)} className="input" />
            </div>
            <div>
              <label className="block text-xs text-text-secondary mb-1">End date</label>
              <input type="date" value={substituteEnd} onChange={(ev) => setSubstituteEnd(ev.target.value)} className="input" />
            </div>
          </div>
          <Alert>{substituteError}</Alert>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={closeSubstitute}>
              Cancel
            </Button>
            <Button
              variant="success"
              disabled={!substituteTrainer || !substituteStart || !substituteEnd || assigningSubstitute}
              onClick={() => handleAssignSubstitute(substituteId)}
            >
              {assigningSubstitute ? 'Assigning…' : 'Confirm'}
            </Button>
          </div>
        </div>
      </Modal>

      <Modal open={withdrawId != null} onClose={closeWithdraw} title="Withdraw enrollment">
        <div className="space-y-3">
          <p className="text-sm text-text-secondary">
            Withdraw <strong>{withdrawEnrollment?.student_name}</strong> from {withdrawEnrollment?.course_name}.
          </p>
          {withdrawEnrollment?.student_source_type === 'B2C' && (
            <>
              <input
                type="number"
                step="0.01"
                min="0"
                placeholder="Refund amount (₹, optional)"
                value={withdrawRefundAmount}
                onChange={(ev) => setWithdrawRefundAmount(ev.target.value)}
                className="input"
              />
              <input
                type="text"
                placeholder="Refund note (optional)"
                value={withdrawRefundNote}
                onChange={(ev) => setWithdrawRefundNote(ev.target.value)}
                className="input"
              />
            </>
          )}
          <p className="text-xs text-text-tertiary">
            Any pending installments will be cancelled. Classes already taught stay on record.
          </p>
          <Alert>{withdrawError}</Alert>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={closeWithdraw}>
              Cancel
            </Button>
            <Button variant="danger" disabled={withdrawing} onClick={() => handleWithdraw(withdrawId)}>
              {withdrawing ? 'Withdrawing…' : 'Confirm withdrawal'}
            </Button>
          </div>
        </div>
      </Modal>

      <Modal open={pauseId != null} onClose={closePause} title="Pause enrollment">
        <div className="space-y-3">
          <div>
            <label className="block text-xs text-text-secondary mb-1">Pause from</label>
            <input
              required
              type="date"
              value={pauseDate}
              onChange={(ev) => setPauseDate(ev.target.value)}
              className="input"
            />
          </div>
          <input
            type="text"
            placeholder="Reason (optional)"
            value={pauseReason}
            onChange={(ev) => setPauseReason(ev.target.value)}
            className="input"
          />
          <p className="text-xs text-text-tertiary">
            Attendance can't be marked for this enrollment from the pause date onward until it's resumed. Classes
            already recorded before this date are unaffected.
          </p>
          <Alert>{pauseError}</Alert>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={closePause}>
              Cancel
            </Button>
            <Button variant="success" disabled={pausing || !pauseDate} onClick={() => handlePause(pauseId)}>
              {pausing ? 'Pausing…' : 'Confirm pause'}
            </Button>
          </div>
        </div>
      </Modal>

      <Modal open={resumeId != null} onClose={closeResume} title="Resume enrollment">
        <div className="space-y-3">
          <div>
            <label className="block text-xs text-text-secondary mb-1">Resume from</label>
            <input
              required
              type="date"
              value={resumeDate}
              onChange={(ev) => setResumeDate(ev.target.value)}
              className="input"
            />
          </div>
          <p className="text-xs text-text-tertiary">
            Attendance can be marked again starting on this date. The paused period itself stays locked.
          </p>
          <Alert>{resumeError}</Alert>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={closeResume}>
              Cancel
            </Button>
            <Button variant="success" disabled={resuming || !resumeDate} onClick={() => handleResume(resumeId)}>
              {resuming ? 'Resuming…' : 'Confirm resume'}
            </Button>
          </div>
        </div>
      </Modal>

      <Modal open={editResumeDateId != null} onClose={closeEditResumeDate} title="Edit resume date">
        <div className="space-y-3">
          <div>
            <label className="block text-xs text-text-secondary mb-1">Resume date</label>
            <input
              required
              type="date"
              value={editResumeDateValue}
              onChange={(ev) => setEditResumeDateValue(ev.target.value)}
              className="input"
            />
          </div>
          <p className="text-xs text-text-tertiary">
            Corrects a previously-set resume date — e.g. it was accidentally resumed on the wrong day. Moving it
            later is blocked if any class is already marked in the days that would newly become locked.
          </p>
          <Alert>{editResumeDateError}</Alert>
          <div className="flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={closeEditResumeDate}>
              Cancel
            </Button>
            <Button
              variant="success"
              disabled={editingResumeDate || !editResumeDateValue}
              onClick={() => handleEditResumeDate(editResumeDateId)}
            >
              {editingResumeDate ? 'Saving…' : 'Save'}
            </Button>
          </div>
        </div>
      </Modal>

      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <input
          placeholder="Search by student, course, or trainer…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="input max-w-sm"
        />
        <div className="flex gap-2 shrink-0">
          <Button
            variant={filterChips.length > 0 ? 'primary' : 'secondary'}
            onClick={() => { setSortFilterTab('sort'); setFilterPanelOpen(true) }}
          >
            <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4">
              <path fillRule="evenodd" d="M2.628 1.601C5.028 1.206 7.49 1 10 1s4.973.206 7.372.601a.75.75 0 01.628.74v2.288a2.25 2.25 0 01-.659 1.59l-4.682 4.683a2.25 2.25 0 00-.659 1.59v3.037c0 .684-.31 1.33-.844 1.757l-1.937 1.55A.75.75 0 018 18.25v-5.757a2.25 2.25 0 00-.659-1.591L2.659 6.22A2.25 2.25 0 012 4.629V2.34a.75.75 0 01.628-.74z" clipRule="evenodd" />
            </svg>
            Filters &amp; Sort
          </Button>
          {['ongoing', 'paused'].map((t) => (
            <Button
              key={t}
              variant={!statusFilter && tab === t ? 'primary' : 'secondary'}
              className="capitalize"
              onClick={() => { setTab(t); setStatusFilter('') }}
            >
              {t}
            </Button>
          ))}
        </div>
      </div>

      <Modal open={filterPanelOpen} onClose={() => setFilterPanelOpen(false)} title="Sort & Filters" maxWidthClass="max-w-md">
        <div className="flex gap-2 mb-5">
          {[['sort', 'Sort By'], ['filter', 'Filter']].map(([tabKey, label]) => (
            <button
              key={tabKey}
              type="button"
              onClick={() => setSortFilterTab(tabKey)}
              className={`rounded-full px-5 py-2 text-sm font-medium transition-colors duration-150 ease-out focus-ring ${
                sortFilterTab === tabKey
                  ? 'bg-primary text-white'
                  : 'bg-white border border-gray-300 text-navy hover:bg-surface-sunken'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {sortFilterTab === 'sort' ? (
          <div className="space-y-4">
            {SORT_FIELDS.map((field, i) => (
              <div key={field.key} className={i > 0 ? 'pt-4 border-t border-gray-100' : ''}>
                <label className="block text-xs font-medium text-text-secondary mb-1.5">{field.label}</label>
                <div className="flex gap-2">
                  {field.options.map((o) => (
                    <button
                      key={o.value}
                      type="button"
                      onClick={() => setSortBy(o.value)}
                      className={`rounded-full px-4 py-1.5 text-sm font-medium transition-colors duration-150 ease-out focus-ring ${
                        sortBy === o.value
                          ? 'bg-primary text-white'
                          : 'bg-white border border-gray-300 text-navy hover:bg-surface-sunken'
                      }`}
                    >
                      {o.label}
                    </button>
                  ))}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div className="space-y-3">
            <div>
              <label className="block text-xs font-medium text-text-secondary mb-1">Course</label>
              <select value={courseFilter} onChange={(e) => setCourseFilter(e.target.value)} className="input">
                <option value="">All courses</option>
                {courses.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            </div>
            <div>
              <label className="block text-xs font-medium text-text-secondary mb-1">Status</label>
              <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} className="input">
                <option value="">All statuses</option>
                {STATUS_FILTER_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            </div>
            <div>
              <label className="block text-xs font-medium text-text-secondary mb-1">Trainer</label>
              <SearchableSelect
                placeholder="All trainers"
                value={trainerFilter}
                selectedLabel={trainerFilterLabel}
                onChange={(v, o) => { setTrainerFilter(v); setTrainerFilterLabel(o?.label || '') }}
                loadOptions={(q) =>
                  pickerSearch.trainers(q, { status: '' }).then((ts) => (q ? ts : [{ value: '', label: 'All trainers' }, ...ts]))
                }
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-text-secondary mb-1">Client</label>
              <SearchableSelect
                placeholder="All clients"
                value={clientFilter}
                selectedLabel={clientFilterLabel}
                onChange={(v, o) => { setClientFilter(v); setClientFilterLabel(o?.label || '') }}
                loadOptions={(q) =>
                  pickerSearch.clients(q, { status: '' }).then((cs) => (q ? cs : [{ value: '', label: 'All clients' }, ...cs]))
                }
              />
            </div>
          </div>
        )}

        <div className="flex items-center gap-3 mt-6 pt-4 border-t border-gray-100">
          <Button variant="ghost" onClick={clearAllFilters}>Clear</Button>
          <Button className="flex-1" onClick={() => setFilterPanelOpen(false)}>Apply</Button>
        </div>
      </Modal>

      {filterChips.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 mb-4">
          {filterChips.map((chip) => (
            <button
              key={chip.key}
              onClick={chip.clear}
              className="inline-flex items-center gap-1.5 rounded-full bg-primary-tint text-primary text-xs font-medium pl-3 pr-2 py-1 hover:bg-primary/15 transition-colors duration-150 ease-out focus-ring"
            >
              {chip.label}
              <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5">
                <path d="M6.28 5.22a.75.75 0 00-1.06 1.06L8.94 10l-3.72 3.72a.75.75 0 101.06 1.06L10 11.06l3.72 3.72a.75.75 0 101.06-1.06L11.06 10l3.72-3.72a.75.75 0 00-1.06-1.06L10 8.94 6.28 5.22z" />
              </svg>
            </button>
          ))}
          <button onClick={clearAllFilters} className="text-xs font-medium text-text-secondary hover:text-navy hover:underline focus-ring">
            Clear all
          </button>
        </div>
      )}

      <Card className="p-0 overflow-x-auto">
        <table className="table">
          <thead className="table-head-row">
            <tr>
              <th className="table-head-cell">#</th>
              <th className="table-head-cell">Student</th>
              <th className="table-head-cell">Course</th>
              <th className="table-head-cell">Trainer</th>
              <th className="table-head-cell">Schedule</th>
              <th className="table-head-cell">Batch</th>
              <th className="table-head-cell">Progress</th>
              <th className="table-head-cell">Last Class</th>
              <th className="table-head-cell">Status</th>
              {hasEnrollmentActions && <th className="table-head-cell">Actions</th>}
            </tr>
          </thead>
          <tbody>
            {filteredEnrollments.map((e, i) => (
              <tr key={e.id} className="table-row">
                <td className="table-cell text-text-tertiary">{i + 1}</td>
                <td className="table-cell">{e.student_name}</td>
                <td className="table-cell">{e.course_name}</td>
                <td className="table-cell">{e.trainer_name}</td>
                <td className="table-cell text-text-secondary">
                  {formatScheduleBreakdown(e.class_days, e.class_time, e.day_time_overrides)}
                </td>
                <td className="table-cell">{e.batch_number}</td>
                <td className="table-cell tabular-nums">{e.classes_completed}/{e.classes_total}</td>
                <td className="table-cell">{e.last_class_date ? formatDate(e.last_class_date) : '—'}</td>
                <td className="table-cell">
                  <div className="flex flex-col items-start gap-1">
                    <Badge status={e.status} />
                    {e.status === 'paused' && e.current_pause_start && (
                      <span className="text-xs text-text-tertiary">since {formatDate(e.current_pause_start)}</span>
                    )}
                    {e.demo_source_date && (
                      <span className="text-xs text-text-tertiary">via demo {formatDate(e.demo_source_date)}</span>
                    )}
                  </div>
                </td>
                {hasEnrollmentActions && (
                <td className="table-cell">
                  {(e.status === 'ongoing' || e.status === 'paused' || e.status === 'completed') && (
                    <div className="space-y-1">
                      <div className="flex flex-wrap justify-center gap-x-3 gap-y-1">
                        <button onClick={() => openEditSchedule(e)} className="font-medium text-primary hover:underline whitespace-nowrap focus-ring">
                          Edit
                        </button>
                        {e.status === 'ongoing' && (
                          <>
                            <button onClick={() => openTransfer(e.id)} className="font-medium text-primary hover:underline whitespace-nowrap focus-ring">
                              Transfer
                            </button>
                            <button onClick={() => openSubstitute(e.id)} className="font-medium text-primary hover:underline whitespace-nowrap focus-ring">
                              Substitute
                            </button>
                            <button onClick={() => openPause(e.id)} className="font-medium text-primary hover:underline whitespace-nowrap focus-ring">
                              Pause
                            </button>
                          </>
                        )}
                        {e.status === 'paused' && (
                          <button onClick={() => openResume(e.id)} className="font-medium text-primary hover:underline whitespace-nowrap focus-ring">
                            Resume
                          </button>
                        )}
                        {e.last_resume_date && (
                          <button onClick={() => openEditResumeDate(e)} className="font-medium text-primary hover:underline whitespace-nowrap focus-ring">
                            Edit resume date
                          </button>
                        )}
                        {(e.status === 'ongoing' || e.status === 'paused') && (
                          <button onClick={() => openWithdraw(e.id)} className="font-medium text-error hover:underline whitespace-nowrap focus-ring">
                            Withdraw
                          </button>
                        )}
                      </div>
                      {e.status === 'ongoing' && substituteAssignments.filter((sa) => sa.enrollment === e.id).map((sa) => (
                        <div key={sa.id} className="text-xs text-text-tertiary">
                          {sa.substitute_trainer_name} covering {formatDateRange(sa.start_date, sa.end_date)}
                          {' · '}
                          <button
                            disabled={cancellingSubstituteId === sa.id}
                            onClick={() => setCancelSubstituteTarget(sa.id)}
                            className="font-medium text-error hover:underline disabled:opacity-60 focus-ring"
                          >
                            {cancellingSubstituteId === sa.id ? 'Cancelling…' : 'Cancel'}
                          </button>
                        </div>
                      ))}
                    </div>
                  )}
                </td>
                )}
              </tr>
            ))}
            {!loading && filteredEnrollments.length === 0 && (
              <tr><td colSpan={enrollmentColumnCount} className="px-4 py-6 text-center text-text-tertiary">
                {search ? 'No enrollments match your search.' : `No ${effectiveStatus} enrollments.`}
              </td></tr>
            )}
            {loading && (
              <tr><td colSpan={enrollmentColumnCount} className="px-4 py-6 text-center text-text-tertiary">Loading…</td></tr>
            )}
          </tbody>
        </table>
      </Card>

      {!loading && enrollments.length > 0 && (
        <div className="flex items-center justify-between mt-3">
          <p className="text-xs text-text-tertiary">
            Showing {filteredEnrollments.length} {effectiveStatus} enrollment{filteredEnrollments.length === 1 ? '' : 's'}
            {hasMore && ` (${enrollments.length} of ${enrollmentCount} loaded overall — search, trainer, and client apply across everything, but status and course only apply to what's loaded)`}
          </p>
          <div className="flex gap-4">
            {page > 1 && (
              <button onClick={loadLess} className="text-xs font-medium text-primary hover:underline focus-ring">
                Load less
              </button>
            )}
            {hasMore && (
              <button
                disabled={loadingMore}
                onClick={loadMore}
                className="text-xs font-medium text-primary hover:underline disabled:opacity-60 focus-ring"
              >
                {loadingMore ? 'Loading…' : 'Load more'}
              </button>
            )}
          </div>
        </div>
      )}

      <ConfirmDialog
        open={cancelSubstituteTarget != null}
        onClose={() => setCancelSubstituteTarget(null)}
        onConfirm={handleCancelSubstitute}
        title="Cancel substitute coverage"
        message="Cancel this substitute coverage? The original trainer resumes immediately."
        confirmLabel="Cancel coverage"
        busyLabel="Cancelling…"
        danger
        busy={cancellingSubstituteId === cancelSubstituteTarget}
      />
    </div>
  )
}
