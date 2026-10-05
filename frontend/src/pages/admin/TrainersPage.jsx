import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Alert } from '../../components/Alert'
import { ArchiveTrainerModal } from '../../components/ArchiveTrainerModal'
import { AvailabilityEditor } from '../../components/AvailabilityEditor'
import { Button } from '../../components/Button'
import { Card } from '../../components/Card'
import { Modal } from '../../components/Modal'
import { useApi } from '../../hooks/useApi'
import { usePaginatedList } from '../../hooks/usePaginatedList'

const EMPTY_FORM = { name: '', phone_number: '', place: '', username: '', password: '', default_rate_per_class: '' }

export default function TrainersPage() {
  const api = useApi()
  const [courses, setCourses] = useState([])
  const [search, setSearch] = useState('')
  const [debouncedSearch, setDebouncedSearch] = useState('')
  const [courseFilter, setCourseFilter] = useState('')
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

  // Search is already applied server-side (see trainersPath above) — this only layers
  // the status tab on top of the already-loaded results.
  const filtered = trainers.filter((t) => t.status === statusTab)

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
        <div className="flex flex-wrap gap-3">
          <input
            placeholder="Search by name, trainer ID, or place…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="input max-w-sm"
          />
          <select value={courseFilter} onChange={(e) => setCourseFilter(e.target.value)} className="input max-w-xs">
            <option value="">All courses</option>
            {courses.map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>
        </div>
        <div className="flex gap-2 shrink-0">
          {['active', 'archived'].map((t) => (
            <Button key={t} variant={statusTab === t ? 'primary' : 'secondary'} className="capitalize" onClick={() => setStatusTab(t)}>
              {t}
            </Button>
          ))}
        </div>
      </div>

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
              <tr key={t.id} className="table-row">
                <td className="table-cell text-text-tertiary">{i + 1}</td>
                <td className="table-cell">
                  <Link to={`/admin/trainers/${t.id}`} className="font-medium text-primary hover:underline focus-ring">{t.name}</Link>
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
                <td className="table-cell">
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
            {hasMore && ` (${trainers.length} of ${trainersCount} loaded overall — the status tab only applies to what's loaded)`}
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
