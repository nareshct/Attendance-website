import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Alert } from '../../components/Alert'
import { ArchiveStudentModal } from '../../components/ArchiveStudentModal'
import { Badge } from '../../components/Badge'
import { Button } from '../../components/Button'
import { Card } from '../../components/Card'
import { Modal } from '../../components/Modal'
import { SearchableSelect } from '../../components/SearchableSelect'
import { useApi } from '../../hooks/useApi'
import { usePaginatedList } from '../../hooks/usePaginatedList'
import { usePickerSearch } from '../../hooks/usePickerSearch'

const GRADES = Array.from({ length: 10 }, (_, i) => String(i + 3)) // std 3-12

const SORT_FIELDS = [
  { key: 'name', label: 'Name', options: [{ value: 'name_asc', label: 'A–Z' }, { value: 'name_desc', label: 'Z–A' }] },
  {
    key: 'progress',
    label: 'Progress',
    options: [{ value: 'progress_asc', label: 'Low to High' }, { value: 'progress_desc', label: 'High to Low' }],
  },
]
const SORT_OPTIONS = SORT_FIELDS.flatMap((f) => f.options.map((o) => ({ value: o.value, label: `${f.label} (${o.label})` })))

// Same union of values the table's Status column renders (Enrollment.STATUS_CHOICES
// for a 1:1 student, BatchEnrollment.STATUS_CHOICES for a batch-only student), plus
// "none" for a student with neither yet — matches the "—" the table shows them.
const STATUS_FILTER_OPTIONS = [
  { value: 'ongoing', label: 'Ongoing' },
  { value: 'paused', label: 'Paused' },
  { value: 'completed', label: 'Completed' },
  { value: 'active', label: 'Active (batch)' },
  { value: 'withdrawn', label: 'Withdrawn' },
  { value: 'none', label: 'Not enrolled' },
]

function studentEnrollmentStatus(student, studentPrimaryEnrollment, studentPrimaryBatchEnrollment) {
  return studentPrimaryEnrollment[student.id]?.status || studentPrimaryBatchEnrollment[student.id]?.status || 'none'
}

// Progress is only tracked per-student for 1:1 enrollments (classes_completed/total) —
// batch students and students with no enrollment yet have nothing to rank, so they
// always sink to the bottom regardless of sort direction, rather than reading as "0%".
function progressRatio(student, studentPrimaryEnrollment) {
  const e = studentPrimaryEnrollment[student.id]
  if (!e || !e.classes_total) return null
  return e.classes_completed / e.classes_total
}

function compareStudents(a, b, sortBy, studentPrimaryEnrollment) {
  switch (sortBy) {
    case 'name_desc':
      return b.name.localeCompare(a.name)
    case 'progress_asc':
    case 'progress_desc': {
      const pa = progressRatio(a, studentPrimaryEnrollment)
      const pb = progressRatio(b, studentPrimaryEnrollment)
      if (pa === null && pb === null) return a.name.localeCompare(b.name)
      if (pa === null) return 1
      if (pb === null) return -1
      const diff = sortBy === 'progress_asc' ? pa - pb : pb - pa
      return diff || a.name.localeCompare(b.name)
    }
    default:
      return a.name.localeCompare(b.name)
  }
}

const EMPTY_FORM = {
  name: '', grade: '', source_type: 'B2B', client: '',
  parent_name: '', place: '', parent_phone_number: '',
}

export default function StudentsPage() {
  const api = useApi()
  const navigate = useNavigate()
  const pickerSearch = usePickerSearch()
  const [clients, setClients] = useState([])
  const [languages, setLanguages] = useState([])
  const [studentLanguages, setStudentLanguages] = useState([])
  const [enrollments, setEnrollments] = useState([])
  const [batches, setBatches] = useState([])
  const [batchEnrollments, setBatchEnrollments] = useState([])
  const [search, setSearch] = useState('')
  const [debouncedSearch, setDebouncedSearch] = useState('')
  const [statusTab, setStatusTab] = useState('active')
  const [sortBy, setSortBy] = useState('name_asc')
  const [sourceFilter, setSourceFilter] = useState('')
  const [clientFilter, setClientFilter] = useState('')
  const [clientFilterLabel, setClientFilterLabel] = useState('')
  const [enrollmentStatusFilter, setEnrollmentStatusFilter] = useState('')
  const [trainerFilter, setTrainerFilter] = useState('')
  const [trainerFilterLabel, setTrainerFilterLabel] = useState('')
  const [courseFilter, setCourseFilter] = useState('')
  const [courseFilterLabel, setCourseFilterLabel] = useState('')
  const [filterPanelOpen, setFilterPanelOpen] = useState(false)
  const [sortFilterTab, setSortFilterTab] = useState('sort')
  const [showForm, setShowForm] = useState(false)
  const [form, setForm] = useState(EMPTY_FORM)
  const [error, setError] = useState('')
  // Separate from `error` (page banner: list-load/unarchive failures) so the "Add
  // student" form's own error doesn't also render behind the modal in that banner.
  const [formError, setFormError] = useState('')
  const [submitting, setSubmitting] = useState(false)

  // Debounced so rapid typing doesn't fire a request per keystroke — the actual search
  // runs server-side (see StudentViewSet.search_fields), so it always covers every
  // student regardless of how many pages have been loaded.
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search), 300)
    return () => clearTimeout(timer)
  }, [search])

  const studentsPath = debouncedSearch ? `/api/students/?search=${encodeURIComponent(debouncedSearch)}` : '/api/students/'
  const {
    items: students, count: studentCount, hasMore, loading, loadingMore, reload, loadMore, loadLess, page,
  } = usePaginatedList(studentsPath)

  useEffect(() => {
    reload().catch((err) => setError(err.message))
  }, [reload])

  useEffect(() => {
    // Kept as a full unbounded fetch (unlike the filter pickers below) — this feeds the
    // "Add student" form's native <select> of active clients, which isn't a
    // SearchableSelect and so isn't converted to search-as-you-type here.
    api('/api/clients/').then(setClients).catch(() => {})
    api('/api/languages/').then(setLanguages).catch(() => {})
    api('/api/enrollments/').then(setEnrollments).catch(() => {})
    // The batch catalog itself stays small (a handful to a few dozen), unlike batch
    // *enrollments* below — safe to fetch unbounded, same as courses/trainers elsewhere.
    api('/api/batches/').then(setBatches).catch(() => {})
    // /api/batch-enrollments/ is paginated and — unlike 1:1 enrollments — a single batch
    // alone can easily hold 100+ rows (a real Excel import already has), so this walks
    // every page explicitly rather than risking api()'s fail-loud "more results than
    // fetched" guard on a plain unbounded call.
    async function loadAllBatchEnrollments() {
      let page = 1
      let all = []
      for (;;) {
        const data = await api(`/api/batch-enrollments/?page=${page}`, { raw: true })
        all = all.concat(data.results)
        if (!data.next) break
        page += 1
      }
      setBatchEnrollments(all)
    }
    loadAllBatchEnrollments().catch(() => {})
  }, [api])

  const studentTrainerIds = {}
  const studentCourseIds = {}
  const studentPrimaryEnrollment = {}
  for (const e of enrollments) {
    ;(studentTrainerIds[e.student] ??= new Set()).add(e.trainer)
    ;(studentCourseIds[e.student] ??= new Set()).add(e.course)

    // One row per student — prefer their ongoing enrollment; among enrollments with the
    // same status, the most recently started one wins.
    const current = studentPrimaryEnrollment[e.student]
    const isCurrent = (s) => s === 'ongoing' || s === 'paused'
    if (
      !current ||
      (isCurrent(e.status) && !isCurrent(current.status)) ||
      (isCurrent(e.status) === isCurrent(current.status) && e.start_date > current.start_date)
    ) {
      studentPrimaryEnrollment[e.student] = e
    }
  }

  // Same "one row per student" idea as studentPrimaryEnrollment above, but for group
  // batches (see the batches app) — a student can be in a batch instead of, or as well
  // as, a 1:1 Enrollment, and the Course/Batch column below previously only ever looked
  // at 1:1 enrollments, so a batch-only student always showed "—".
  const batchesById = Object.fromEntries(batches.map((b) => [b.id, b]))
  const studentPrimaryBatchEnrollment = {}
  for (const be of batchEnrollments) {
    // Also feeds the "All classes" filter below, so a batch-only student's course
    // still matches it — batches have no single trainer to add to studentTrainerIds
    // the same way (trainer_names is free text, not a trainer id), so the "All
    // trainers" filter still only ever matches 1:1 enrollments.
    const courseId = batchesById[be.batch]?.course
    if (courseId != null) (studentCourseIds[be.student] ??= new Set()).add(courseId)

    const current = studentPrimaryBatchEnrollment[be.student]
    if (
      !current ||
      (be.status === 'active' && current.status !== 'active') ||
      (be.status === current.status && be.joined_date > current.joined_date)
    ) {
      studentPrimaryBatchEnrollment[be.student] = be
    }
  }

  // Search is already applied server-side (see studentsPath above) — this only layers
  // the status tab and dropdown filters on top of the already-matching results, then
  // sorts A-Z by name (the API itself orders by plain SQL `name`, which is byte-order —
  // "Abi" before "abi" — rather than the locale-aware order this re-sort produces, to
  // stay consistent with EnrollmentsPage.jsx/MyStudentsPage.jsx's client-side sort).
  const filtered = students
    .filter((s) => {
      const matchesStatus = s.status === statusTab
      const matchesSource = !sourceFilter || s.source_type === sourceFilter
      const matchesClient = sourceFilter !== 'B2B' || !clientFilter || String(s.client) === clientFilter
      const matchesEnrollmentStatus =
        !enrollmentStatusFilter || studentEnrollmentStatus(s, studentPrimaryEnrollment, studentPrimaryBatchEnrollment) === enrollmentStatusFilter
      const matchesTrainer = !trainerFilter || (studentTrainerIds[s.id]?.has(Number(trainerFilter)) ?? false)
      const matchesCourse = !courseFilter || (studentCourseIds[s.id]?.has(Number(courseFilter)) ?? false)
      return matchesStatus && matchesSource && matchesClient && matchesEnrollmentStatus && matchesTrainer && matchesCourse
    })
    .sort((a, b) => compareStudents(a, b, sortBy, studentPrimaryEnrollment))

  const filterChips = []
  if (sourceFilter) {
    filterChips.push({
      key: 'source',
      label: `Source: ${sourceFilter}`,
      clear: () => { setSourceFilter(''); setClientFilter(''); setClientFilterLabel('') },
    })
  }
  if (sourceFilter === 'B2B' && clientFilter) {
    filterChips.push({ key: 'client', label: `Client: ${clientFilterLabel}`, clear: () => { setClientFilter(''); setClientFilterLabel('') } })
  }
  if (enrollmentStatusFilter) {
    filterChips.push({
      key: 'status',
      label: `Status: ${STATUS_FILTER_OPTIONS.find((o) => o.value === enrollmentStatusFilter).label}`,
      clear: () => setEnrollmentStatusFilter(''),
    })
  }
  if (trainerFilter) filterChips.push({ key: 'trainer', label: `Trainer: ${trainerFilterLabel}`, clear: () => { setTrainerFilter(''); setTrainerFilterLabel('') } })
  if (courseFilter) filterChips.push({ key: 'course', label: `Class: ${courseFilterLabel}`, clear: () => { setCourseFilter(''); setCourseFilterLabel('') } })
  if (sortBy !== 'name_asc') {
    filterChips.push({ key: 'sort', label: `Sort: ${SORT_OPTIONS.find((o) => o.value === sortBy).label}`, clear: () => setSortBy('name_asc') })
  }

  function clearAllFilters() {
    setSourceFilter('')
    setClientFilter('')
    setClientFilterLabel('')
    setEnrollmentStatusFilter('')
    setTrainerFilter('')
    setTrainerFilterLabel('')
    setCourseFilter('')
    setCourseFilterLabel('')
    setSortBy('name_asc')
  }

  async function handleSubmit(e) {
    e.preventDefault()
    setSubmitting(true)
    setFormError('')
    try {
      await api('/api/students/', {
        method: 'POST',
        body: {
          name: form.name,
          grade: form.grade,
          parent_name: form.parent_name,
          place: form.place,
          parent_phone_number: form.parent_phone_number,
          source_type: form.source_type,
          client: form.source_type === 'B2B' ? form.client || null : null,
          languages: studentLanguages,
        },
      })

      setForm(EMPTY_FORM)
      setStudentLanguages([])
      setShowForm(false)
      await reload()
    } catch (err) {
      setFormError(err.message)
    } finally {
      setSubmitting(false)
    }
  }

  function toggleStudentLanguage(languageId) {
    setStudentLanguages((ls) => (ls.includes(languageId) ? ls.filter((l) => l !== languageId) : [...ls, languageId]))
  }

  const [archiveTarget, setArchiveTarget] = useState(null)

  async function handleUnarchive(id) {
    setError('')
    try {
      await api(`/api/students/${id}/unarchive/`, { method: 'POST' })
      await reload()
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-2xl font-semibold text-navy">Students</h1>
        <Button onClick={() => { setShowForm(true); setFormError('') }}>+ Add student</Button>
      </div>

      <Alert className="mb-4">{error}</Alert>

      <Modal open={showForm} onClose={() => { setShowForm(false); setFormError(''); setStudentLanguages([]) }} title="Add student" maxWidthClass="max-w-2xl">
        <form onSubmit={handleSubmit} className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <input required maxLength={255} placeholder="Student name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="input sm:col-span-2" />

          <select value={form.grade} onChange={(e) => setForm({ ...form, grade: e.target.value })} className="input">
            <option value="">Select grade… (optional)</option>
            {GRADES.map((g) => <option key={g} value={g}>Std {g}</option>)}
          </select>
          <select
            value={form.source_type}
            onChange={(e) => setForm({ ...form, source_type: e.target.value, client: '' })}
            className="input"
          >
            <option value="B2C">B2C</option>
            <option value="B2B">B2B</option>
          </select>
          {form.source_type === 'B2B' && (
            <select required value={form.client} onChange={(e) => setForm({ ...form, client: e.target.value })} className="input">
              <option value="">Select client…</option>
              {clients.filter((c) => c.status === 'active').map((c) => (
                <option key={c.id} value={c.id}>{c.company_name}</option>
              ))}
            </select>
          )}

          <div className="sm:col-span-2">
            <p className="text-sm font-medium text-gray-700 mb-1">Languages this student prefers (optional)</p>
            <p className="text-xs text-text-secondary mb-2">
              Leave none selected to allow any trainer regardless of language — restricting this list also
              restricts which trainers show up when assigning a trainer to this student.
            </p>
            <div className="flex flex-wrap gap-2">
              {languages.map((l) => (
                <button
                  key={l.id}
                  type="button"
                  onClick={() => toggleStudentLanguage(l.id)}
                  className={`text-xs rounded-lg px-3 py-1.5 border transition-colors duration-150 ease-out ${
                    studentLanguages.includes(l.id)
                      ? 'bg-primary text-white border-primary'
                      : 'bg-white border-gray-300 text-navy hover:bg-surface-sunken'
                  }`}
                >
                  {l.name}
                </button>
              ))}
            </div>
          </div>

          <p className="sm:col-span-2 text-xs text-text-tertiary -mb-1">Optional — parent details</p>
          <input maxLength={255} placeholder="Parent name" value={form.parent_name} onChange={(e) => setForm({ ...form, parent_name: e.target.value })} className="input" />
          <input maxLength={20} placeholder="Parent phone" value={form.parent_phone_number} onChange={(e) => setForm({ ...form, parent_phone_number: e.target.value })} className="input" />
          <input maxLength={255} placeholder="Place" value={form.place} onChange={(e) => setForm({ ...form, place: e.target.value })} className="input" />

          <p className="sm:col-span-2 text-xs text-text-tertiary -mt-1">
            Course, trainer, schedule, and payment plan are set up next in Enrollments.
          </p>
          <Alert className="sm:col-span-2">{formError}</Alert>
          <div className="sm:col-span-2 flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={() => { setShowForm(false); setFormError(''); setStudentLanguages([]) }}>
              Cancel
            </Button>
            <Button type="submit" variant="success" disabled={submitting}>
              {submitting ? 'Saving…' : 'Save student'}
            </Button>
          </div>
        </form>
      </Modal>

      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <input
          placeholder="Search by name or student ID…"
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
          {['active', 'archived'].map((t) => (
            <Button key={t} variant={statusTab === t ? 'primary' : 'secondary'} className="capitalize" onClick={() => setStatusTab(t)}>
              {t}
            </Button>
          ))}
        </div>
      </div>

      <Modal open={filterPanelOpen} onClose={() => setFilterPanelOpen(false)} title="Sort & Filters" maxWidthClass="max-w-md">
        <div className="flex gap-2 mb-5">
          {[['sort', 'Sort By'], ['filter', 'Filter']].map(([tab, label]) => (
            <button
              key={tab}
              type="button"
              onClick={() => setSortFilterTab(tab)}
              className={`rounded-full px-5 py-2 text-sm font-medium transition-colors duration-150 ease-out focus-ring ${
                sortFilterTab === tab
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
              <label className="block text-xs font-medium text-text-secondary mb-1">Source</label>
              <select
                value={sourceFilter}
                onChange={(e) => {
                  setSourceFilter(e.target.value)
                  setClientFilter('')
                  setClientFilterLabel('')
                }}
                className="input"
              >
                <option value="">All sources</option>
                <option value="B2C">B2C</option>
                <option value="B2B">B2B</option>
              </select>
            </div>
            {sourceFilter === 'B2B' && (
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
            )}
            <div>
              <label className="block text-xs font-medium text-text-secondary mb-1">Status</label>
              <select value={enrollmentStatusFilter} onChange={(e) => setEnrollmentStatusFilter(e.target.value)} className="input">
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
              <label className="block text-xs font-medium text-text-secondary mb-1">Classes</label>
              <SearchableSelect
                placeholder="All classes"
                value={courseFilter}
                selectedLabel={courseFilterLabel}
                onChange={(v, o) => { setCourseFilter(v); setCourseFilterLabel(o?.label || '') }}
                loadOptions={(q) => pickerSearch.courses(q).then((cs) => (q ? cs : [{ value: '', label: 'All classes' }, ...cs]))}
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
              <th className="table-head-cell">Name</th>
              <th className="table-head-cell">Client</th>
              <th className="table-head-cell">Course/Batch</th>
              <th className="table-head-cell">Progress</th>
              <th className="table-head-cell">Status</th>
              <th className="table-head-cell">Actions</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map((s, i) => (
              <tr key={s.id} className="table-row cursor-pointer" onClick={() => navigate(`/admin/students/${s.id}`)}>
                <td className="table-cell text-text-tertiary">{i + 1}</td>
                <td className="table-cell">
                  <Link
                    to={`/admin/students/${s.id}`}
                    onClick={(e) => e.stopPropagation()}
                    className="font-medium text-gray-700 focus-ring"
                  >
                    {s.name}
                  </Link>
                </td>
                <td className="table-cell">{s.source_type === 'B2B' ? (s.client_name || '—') : 'Own'}</td>
                <td className="table-cell">
                  {studentPrimaryEnrollment[s.id] ? (
                    `${studentPrimaryEnrollment[s.id].course_name} — Batch ${studentPrimaryEnrollment[s.id].batch_number}`
                  ) : studentPrimaryBatchEnrollment[s.id] ? (
                    `${batchesById[studentPrimaryBatchEnrollment[s.id].batch]?.course_name || '—'} — ${batchesById[studentPrimaryBatchEnrollment[s.id].batch]?.name || 'batch'}`
                  ) : (
                    '—'
                  )}
                </td>
                <td className="table-cell tabular-nums">
                  {studentPrimaryEnrollment[s.id] ? (
                    `${studentPrimaryEnrollment[s.id].classes_completed}/${studentPrimaryEnrollment[s.id].classes_total}`
                  ) : studentPrimaryBatchEnrollment[s.id] ? (
                    <span className="text-text-tertiary text-xs">not tracked per student</span>
                  ) : (
                    '—'
                  )}
                </td>
                <td className="table-cell">
                  {studentPrimaryEnrollment[s.id] ? (
                    <Badge status={studentPrimaryEnrollment[s.id].status} />
                  ) : studentPrimaryBatchEnrollment[s.id] ? (
                    <Badge status={studentPrimaryBatchEnrollment[s.id].status} />
                  ) : (
                    '—'
                  )}
                </td>
                <td className="table-cell" onClick={(e) => e.stopPropagation()}>
                  {s.status === 'active' ? (
                    <button onClick={() => setArchiveTarget(s)} className="text-xs text-text-secondary hover:text-error focus-ring">
                      Archive
                    </button>
                  ) : (
                    <button onClick={() => handleUnarchive(s.id)} className="text-xs text-text-secondary hover:text-success focus-ring">
                      Unarchive
                    </button>
                  )}
                </td>
              </tr>
            ))}
            {!loading && filtered.length === 0 && (
              <tr><td colSpan={7} className="px-4 py-6 text-center text-text-tertiary">No students found.</td></tr>
            )}
            {loading && (
              <tr><td colSpan={7} className="px-4 py-6 text-center text-text-tertiary">Loading…</td></tr>
            )}
          </tbody>
        </table>
      </Card>

      {!loading && students.length > 0 && (
        <div className="flex items-center justify-between mt-3">
          <p className="text-xs text-text-tertiary">
            Loaded {students.length} of {studentCount} students
            {hasMore && ' — search covers everyone; status and dropdown filters only apply to what\'s loaded'}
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

      <ArchiveStudentModal
        open={Boolean(archiveTarget)}
        studentId={archiveTarget?.id}
        studentName={archiveTarget?.name}
        sourceType={archiveTarget?.source_type}
        onClose={() => setArchiveTarget(null)}
        onArchived={reload}
      />
    </div>
  )
}
