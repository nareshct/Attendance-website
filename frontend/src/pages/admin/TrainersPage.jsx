import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Alert } from '../../components/Alert'
import { ArchiveTrainerModal } from '../../components/ArchiveTrainerModal'
import { AvailabilityEditor } from '../../components/AvailabilityEditor'
import { Button } from '../../components/Button'
import { Card } from '../../components/Card'
import { Modal } from '../../components/Modal'
import { useApi } from '../../hooks/useApi'
import { usePaginatedList } from '../../hooks/usePaginatedList'

const EMPTY_FORM = { name: '', phone_number: '', place: '', username: '', password: '', default_rate_per_class: '' }

const SORT_FIELDS = [
  { key: 'name', label: 'Name', options: [{ value: 'name_asc', label: 'A–Z' }, { value: 'name_desc', label: 'Z–A' }] },
  {
    key: 'active_students',
    label: 'Active students',
    options: [{ value: 'active_students_asc', label: 'Low to High' }, { value: 'active_students_desc', label: 'High to Low' }],
  },
  {
    key: 'payout_pending',
    label: 'Payout pending',
    options: [{ value: 'payout_pending_asc', label: 'Low to High' }, { value: 'payout_pending_desc', label: 'High to Low' }],
  },
]
const SORT_OPTIONS = SORT_FIELDS.flatMap((f) => f.options.map((o) => ({ value: o.value, label: `${f.label} (${o.label})` })))

function compareTrainers(a, b, sortBy) {
  switch (sortBy) {
    case 'name_desc':
      return b.name.localeCompare(a.name)
    case 'active_students_asc':
      return a.active_student_count - b.active_student_count || a.name.localeCompare(b.name)
    case 'active_students_desc':
      return b.active_student_count - a.active_student_count || a.name.localeCompare(b.name)
    case 'payout_pending_asc':
      return Number(a.payout_pending) - Number(b.payout_pending) || a.name.localeCompare(b.name)
    case 'payout_pending_desc':
      return Number(b.payout_pending) - Number(a.payout_pending) || a.name.localeCompare(b.name)
    default:
      return a.name.localeCompare(b.name)
  }
}

export default function TrainersPage() {
  const api = useApi()
  const navigate = useNavigate()
  const [courses, setCourses] = useState([])
  const [search, setSearch] = useState('')
  const [debouncedSearch, setDebouncedSearch] = useState('')
  const [courseFilter, setCourseFilter] = useState('')
  const [languageFilter, setLanguageFilter] = useState('')
  const [placeFilter, setPlaceFilter] = useState('')
  const [sortBy, setSortBy] = useState('name_asc')
  const [filterPanelOpen, setFilterPanelOpen] = useState(false)
  const [sortFilterTab, setSortFilterTab] = useState('sort')
  const [statusTab, setStatusTab] = useState('active')
  const [showForm, setShowForm] = useState(false)
  const [form, setForm] = useState(EMPTY_FORM)
  const [rates, setRates] = useState([])
  const [qualifiedCourses, setQualifiedCourses] = useState([])
  const [languages, setLanguages] = useState([])
  const [trainerLanguages, setTrainerLanguages] = useState([])
  const [availability, setAvailability] = useState({})
  const [error, setError] = useState('')
  // Separate from `error` (page banner: list-load failures) so the onboarding form's
  // own error doesn't also render behind the modal in that banner.
  const [formError, setFormError] = useState('')
  const [submitting, setSubmitting] = useState(false)

  // Debounced so rapid typing doesn't fire a request per keystroke — the actual search
  // runs server-side (see TrainerViewSet.search_fields), so it always covers every
  // trainer regardless of how many pages have been loaded.
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search), 300)
    return () => clearTimeout(timer)
  }, [search])

  const trainersParams = []
  if (debouncedSearch) trainersParams.push(`search=${encodeURIComponent(debouncedSearch)}`)
  if (courseFilter) trainersParams.push(`course=${courseFilter}`)
  if (languageFilter) trainersParams.push(`language=${languageFilter}`)
  const trainersPath = `/api/trainers/${trainersParams.length ? `?${trainersParams.join('&')}` : ''}`
  const {
    items: trainers, count: trainersCount, hasMore, loading, loadingMore,
    reload: loadTrainers, loadMore, loadLess, page,
  } = usePaginatedList(trainersPath)

  useEffect(() => {
    loadTrainers().catch((err) => setError(err.message))
  }, [loadTrainers])

  useEffect(() => {
    api('/api/courses/').then(setCourses).catch(() => {})
    api('/api/languages/').then(setLanguages).catch(() => {})
  }, [api])

  // Place has no backend filter param (unlike course/language, both real relations with
  // an "unrestricted if empty" meaning worth enforcing server-side) — it's plain free
  // text, so this only narrows whatever page happens to be loaded, same tradeoff the
  // status tab already makes (see the "only applies to what's loaded" note below).
  // Scoped to the active statusTab so the dropdown never offers a place that only
  // exists on an archived (or only-active) trainer, which would otherwise always
  // filter down to zero rows in the tab you're actually looking at.
  const placeOptions = [...new Set(trainers.filter((t) => t.status === statusTab).map((t) => t.place).filter(Boolean))].sort()

  // Search/course/language are already applied server-side (see trainersPath above) —
  // this only layers the status tab, place filter, and sort on top of the already-loaded
  // results.
  const filtered = trainers
    .filter((t) => t.status === statusTab && (!placeFilter || t.place === placeFilter))
    .sort((a, b) => compareTrainers(a, b, sortBy))

  const filterChips = []
  if (courseFilter) {
    filterChips.push({
      key: 'course',
      label: `Course: ${courses.find((c) => String(c.id) === courseFilter)?.name || courseFilter}`,
      clear: () => setCourseFilter(''),
    })
  }
  if (languageFilter) {
    filterChips.push({
      key: 'language',
      label: `Language: ${languages.find((l) => String(l.id) === languageFilter)?.name || languageFilter}`,
      clear: () => setLanguageFilter(''),
    })
  }
  if (placeFilter) filterChips.push({ key: 'place', label: `Place: ${placeFilter}`, clear: () => setPlaceFilter('') })
  if (sortBy !== 'name_asc') {
    filterChips.push({ key: 'sort', label: `Sort: ${SORT_OPTIONS.find((o) => o.value === sortBy).label}`, clear: () => setSortBy('name_asc') })
  }

  function clearAllFilters() {
    setCourseFilter('')
    setLanguageFilter('')
    setPlaceFilter('')
    setSortBy('name_asc')
  }

  function updateRate(index, field, value) {
    setRates((rs) => rs.map((r, i) => (i === index ? { ...r, [field]: value } : r)))
  }

  function removeRate(index) {
    setRates((rs) => rs.filter((_, i) => i !== index))
  }

  function toggleQualifiedCourse(courseId) {
    setQualifiedCourses((cs) => (cs.includes(courseId) ? cs.filter((c) => c !== courseId) : [...cs, courseId]))
  }

  function toggleTrainerLanguage(languageId) {
    setTrainerLanguages((ls) => (ls.includes(languageId) ? ls.filter((l) => l !== languageId) : [...ls, languageId]))
  }

  async function handleSubmit(e) {
    e.preventDefault()
    setSubmitting(true)
    setFormError('')
    try {
      const validRates = rates
        .filter((r) => r.course && r.rate_per_class)
        .map((r) => ({ course: Number(r.course), rate_per_class: r.rate_per_class }))
      await api('/api/trainers/', {
        method: 'POST',
        body: { ...form, rates: validRates, qualified_courses: qualifiedCourses, languages: trainerLanguages, availability },
      })
      setForm(EMPTY_FORM)
      setRates([])
      setQualifiedCourses([])
      setTrainerLanguages([])
      setAvailability({})
      setShowForm(false)
      await loadTrainers()
    } catch (err) {
      setFormError(err.message)
    } finally {
      setSubmitting(false)
    }
  }

  const [archiveTarget, setArchiveTarget] = useState(null)

  async function handleUnarchive(id) {
    setError('')
    try {
      await api(`/api/trainers/${id}/unarchive/`, { method: 'POST' })
      await loadTrainers()
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-2xl font-semibold text-navy">Trainers</h1>
        <Button onClick={() => { setShowForm(true); setFormError('') }}>+ Onboard trainer</Button>
      </div>

      <Alert className="mb-4">{error}</Alert>

      <Modal
        open={showForm}
        onClose={() => { setShowForm(false); setFormError(''); setQualifiedCourses([]); setTrainerLanguages([]); setAvailability({}) }}
        title="Onboard trainer"
        maxWidthClass="max-w-2xl"
      >
        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <input required placeholder="Name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="input" />
            <input required placeholder="Phone number" value={form.phone_number} onChange={(e) => setForm({ ...form, phone_number: e.target.value })} className="input" />
            <input required placeholder="Place" value={form.place} onChange={(e) => setForm({ ...form, place: e.target.value })} className="input" />
            <div />
            <input required placeholder="Login username" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} className="input" />
            <input required type="password" placeholder="Login password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} className="input" />
          </div>

          <div>
            <label className="block text-sm font-medium text-gray-700 mb-1">Default rate per class (₹)</label>
            <p className="text-xs text-text-secondary mb-2">Applies to every course this trainer teaches, unless overridden below.</p>
            <input
              required
              placeholder="e.g. 100"
              type="number"
              step="0.01"
              min="0"
              value={form.default_rate_per_class}
              onChange={(e) => setForm({ ...form, default_rate_per_class: e.target.value })}
              className="input max-w-xs"
            />
          </div>

          <div>
            <p className="text-sm font-medium text-gray-700 mb-1">Courses this trainer can teach (optional)</p>
            <p className="text-xs text-text-secondary mb-2">
              Leave none selected to allow every course (default) — restricting this list also restricts which
              trainers show up when assigning this course elsewhere.
            </p>
            <div className="flex flex-wrap gap-2">
              {courses.map((c) => (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => toggleQualifiedCourse(c.id)}
                  className={`text-xs rounded-lg px-3 py-1.5 border transition-colors duration-150 ease-out ${
                    qualifiedCourses.includes(c.id)
                      ? 'bg-primary text-white border-primary'
                      : 'bg-white border-gray-300 text-navy hover:bg-surface-sunken'
                  }`}
                >
                  {c.name}
                </button>
              ))}
            </div>
          </div>

          <div>
            <p className="text-sm font-medium text-gray-700 mb-1">Languages this trainer can teach in (optional)</p>
            <p className="text-xs text-text-secondary mb-2">
              Leave none selected to allow every language (default) — restricting this list also restricts which
              trainers show up for a student with a language preference set.
            </p>
            <div className="flex flex-wrap gap-2">
              {languages.map((l) => (
                <button
                  key={l.id}
                  type="button"
                  onClick={() => toggleTrainerLanguage(l.id)}
                  className={`text-xs rounded-lg px-3 py-1.5 border transition-colors duration-150 ease-out ${
                    trainerLanguages.includes(l.id)
                      ? 'bg-primary text-white border-primary'
                      : 'bg-white border-gray-300 text-navy hover:bg-surface-sunken'
                  }`}
                >
                  {l.name}
                </button>
              ))}
            </div>
          </div>

          <div>
            <p className="text-sm font-medium text-gray-700 mb-1">Availability (optional)</p>
            <p className="text-xs text-text-secondary mb-2">
              Leave every day unchecked to allow scheduling anytime (default) — checking a day restricts this
              trainer to only checked days, within the time range given for each.
            </p>
            <AvailabilityEditor value={availability} onChange={setAvailability} />
          </div>

          <div>
            <p className="text-sm font-medium text-gray-700 mb-1">Course-specific overrides (optional)</p>
            <p className="text-xs text-text-secondary mb-2">Only add a line here if a course should pay a different rate than the default.</p>
            <div className="space-y-2">
              {rates.map((r, i) => (
                <div key={i} className="flex gap-2">
                  <select value={r.course} onChange={(e) => updateRate(i, 'course', e.target.value)} className="input">
                    <option value="">Select course…</option>
                    {courses.map((c) => (
                      <option key={c.id} value={c.id}>{c.name}</option>
                    ))}
                  </select>
                  <input
                    placeholder="Rate per class (₹)"
                    type="number"
                    step="0.01"
                    min="0"
                    value={r.rate_per_class}
                    onChange={(e) => updateRate(i, 'rate_per_class', e.target.value)}
                    className="input"
                  />
                  <button type="button" onClick={() => removeRate(i)} className="text-xs font-medium text-error hover:underline shrink-0 focus-ring">
                    Remove
                  </button>
                </div>
              ))}
            </div>
            <button
              type="button"
              onClick={() => setRates((rs) => [...rs, { course: '', rate_per_class: '' }])}
              className="text-xs font-medium text-primary hover:underline mt-2 focus-ring"
            >
              + Add course override
            </button>
          </div>

          <Alert>{formError}</Alert>
          <div className="flex justify-end gap-3">
            <Button
              type="button"
              variant="ghost"
              onClick={() => { setShowForm(false); setFormError(''); setQualifiedCourses([]); setTrainerLanguages([]); setAvailability({}) }}
            >
              Cancel
            </Button>
            <Button type="submit" variant="success" disabled={submitting}>
              {submitting ? 'Saving…' : 'Save trainer'}
            </Button>
          </div>
        </form>
      </Modal>

      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <input
          placeholder="Search by name, trainer ID, or place…"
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
              <label className="block text-xs font-medium text-text-secondary mb-1">Course</label>
              <select value={courseFilter} onChange={(e) => setCourseFilter(e.target.value)} className="input">
                <option value="">All courses</option>
                {courses.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            </div>
            <div>
              <label className="block text-xs font-medium text-text-secondary mb-1">Language</label>
              <select value={languageFilter} onChange={(e) => setLanguageFilter(e.target.value)} className="input">
                <option value="">All languages</option>
                {languages.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
              </select>
            </div>
            <div>
              <label className="block text-xs font-medium text-text-secondary mb-1">Place</label>
              <select value={placeFilter} onChange={(e) => setPlaceFilter(e.target.value)} className="input">
                <option value="">All places</option>
                {placeOptions.map((p) => <option key={p} value={p}>{p}</option>)}
              </select>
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
              <th className="table-head-cell">Phone</th>
              <th className="table-head-cell">Place</th>
              <th className="table-head-cell">Courses</th>
              <th className="table-head-cell">Languages</th>
              <th className="table-head-cell">Active students</th>
              <th className="table-head-cell">Payout pending</th>
              <th className="table-head-cell">Actions</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map((t, i) => (
              <tr key={t.id} className="table-row cursor-pointer" onClick={() => navigate(`/admin/trainers/${t.id}`)}>
                <td className="table-cell text-text-tertiary">{i + 1}</td>
                <td className="table-cell">
                  <Link
                    to={`/admin/trainers/${t.id}`}
                    onClick={(e) => e.stopPropagation()}
                    className="font-medium text-gray-700 focus-ring"
                  >
                    {t.name}
                  </Link>
                </td>
                <td className="table-cell">{t.phone_number}</td>
                <td className="table-cell">{t.place}</td>
                <td className="table-cell text-text-secondary">
                  {t.qualified_course_names.length > 0 ? t.qualified_course_names.join(', ') : 'All courses'}
                </td>
                <td className="table-cell text-text-secondary">
                  {t.language_names.length > 0 ? t.language_names.join(', ') : 'All languages'}
                </td>
                <td className="table-cell">{t.active_student_count}</td>
                <td className="table-cell tabular-nums text-warning font-medium">₹{t.payout_pending}</td>
                <td className="table-cell" onClick={(e) => e.stopPropagation()}>
                  {t.status === 'active' ? (
                    <button onClick={() => setArchiveTarget(t)} className="text-xs text-text-secondary hover:text-error focus-ring">
                      Archive
                    </button>
                  ) : (
                    <button onClick={() => handleUnarchive(t.id)} className="text-xs text-text-secondary hover:text-success focus-ring">
                      Unarchive
                    </button>
                  )}
                </td>
              </tr>
            ))}
            {!loading && filtered.length === 0 && (
              <tr><td colSpan={9} className="px-4 py-6 text-center text-text-tertiary">No trainers found.</td></tr>
            )}
            {loading && (
              <tr><td colSpan={9} className="px-4 py-6 text-center text-text-tertiary">Loading…</td></tr>
            )}
          </tbody>
        </table>
      </Card>

      {!loading && trainers.length > 0 && (
        <div className="flex items-center justify-between mt-3">
          <p className="text-xs text-text-tertiary">
            Showing {filtered.length} {statusTab} trainer{filtered.length === 1 ? '' : 's'}
            {hasMore && ` (${trainers.length} of ${trainersCount} loaded overall — the status tab and Place filter only apply to what's loaded)`}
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

      <ArchiveTrainerModal
        open={Boolean(archiveTarget)}
        trainerId={archiveTarget?.id}
        trainerName={archiveTarget?.name}
        onClose={() => setArchiveTarget(null)}
        onArchived={loadTrainers}
      />
    </div>
  )
}
