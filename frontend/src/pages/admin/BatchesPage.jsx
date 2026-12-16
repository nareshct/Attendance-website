import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Alert } from '../../components/Alert'
import { Badge } from '../../components/Badge'
import { Button } from '../../components/Button'
import { Card, StatCard } from '../../components/Card'
import { Modal } from '../../components/Modal'
import { SearchableSelect } from '../../components/SearchableSelect'
import { useApi } from '../../hooks/useApi'
import { useHeaderActions } from '../../hooks/useHeaderActions'
import { usePaginatedList } from '../../hooks/usePaginatedList'
import { usePickerSearch } from '../../hooks/usePickerSearch'
import { formatDate } from '../../utils/date'
import { joinNameList } from '../../utils/nameList'
import { DAY_OPTIONS, formatDays, formatTime } from '../../utils/schedule'

const PAYMENT_TYPE_OPTIONS = [
  { value: 'one_time', label: 'One-time payment' },
  { value: 'two_installments', label: 'Two installments' },
  { value: 'three_installments', label: 'Three installments' },
  { value: 'four_installments', label: 'Four installments' },
]

const EMPTY_FORM = {
  name: '', course: '', description: '', total_classes: 24, fee_per_student: '',
  payment_type: 'one_time', start_date: '', class_time: '', class_days: [],
  meet_link: '', trainerEntries: [], // {name, trainerId: number|null}
}

export default function BatchesPage() {
  const api = useApi()
  const navigate = useNavigate()
  const pickerSearch = usePickerSearch()
  const [summary, setSummary] = useState(null)
  const [sourceBreakdown, setSourceBreakdown] = useState(null)
  const [showSourceBreakdown, setShowSourceBreakdown] = useState(false)
  const [search, setSearch] = useState('')
  const [debouncedSearch, setDebouncedSearch] = useState('')
  const [statusTab, setStatusTab] = useState('ongoing')
  const [showForm, setShowForm] = useState(false)
  const [form, setForm] = useState(EMPTY_FORM)
  // 'existing' links a registered Trainer by id (see Batch.trainers / the Code Audit's
  // batch-visibility finding — a name typed by hand can't disambiguate two trainers
  // who share a name, only a real link can); 'new' is free text for anyone else
  // helping run the batch, same as before.
  const [trainerMode, setTrainerMode] = useState('existing')
  const [trainerPick, setTrainerPick] = useState(null) // {id, name} from the picker
  const [trainerNameInput, setTrainerNameInput] = useState('')
  const [error, setError] = useState('')
  // Separate from `error` (page banner: list/summary load failures) so the "New batch"
  // form's own error doesn't also render behind the modal in that banner.
  const [formError, setFormError] = useState('')
  const [submitting, setSubmitting] = useState(false)

  // Debounced so rapid typing doesn't fire a request per keystroke — search runs
  // server-side (see BatchViewSet.search_fields), so it always covers every batch
  // regardless of how many pages have been loaded.
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search), 300)
    return () => clearTimeout(timer)
  }, [search])

  const batchesPath = debouncedSearch ? `/api/batches/?search=${encodeURIComponent(debouncedSearch)}` : '/api/batches/'
  const {
    items: batches, count: batchCount, hasMore, loading, loadingMore, reload: reloadBatches, loadMore, loadLess, page,
  } = usePaginatedList(batchesPath)

  useEffect(() => {
    reloadBatches().catch((err) => setError(err.message))
  }, [reloadBatches])

  const loadSummary = useCallback(() => {
    return api('/api/batches/summary/').then(setSummary)
  }, [api])

  useEffect(() => {
    loadSummary().catch((err) => setError(err.message))
  }, [api, loadSummary])

  function loadSourceBreakdown() {
    setShowSourceBreakdown(true)
    if (sourceBreakdown) return
    api('/api/batches/source_breakdown/').then(setSourceBreakdown).catch((err) => setError(err.message))
  }

  function addTrainerEntry() {
    if (trainerMode === 'existing') {
      if (!trainerPick || form.trainerEntries.some((e) => e.trainerId === trainerPick.id)) return
      setForm((f) => ({ ...f, trainerEntries: [...f.trainerEntries, { name: trainerPick.name, trainerId: trainerPick.id }] }))
      setTrainerPick(null)
      return
    }
    const name = trainerNameInput.trim()
    if (!name || form.trainerEntries.some((e) => e.name === name)) return
    setForm((f) => ({ ...f, trainerEntries: [...f.trainerEntries, { name, trainerId: null }] }))
    setTrainerNameInput('')
  }

  function removeTrainerEntry(index) {
    setForm((f) => ({ ...f, trainerEntries: f.trainerEntries.filter((_, i) => i !== index) }))
  }

  function toggleDay(code) {
    setForm((f) => ({
      ...f,
      class_days: f.class_days.includes(code) ? f.class_days.filter((d) => d !== code) : [...f.class_days, code],
    }))
  }

  // Search is already applied server-side (see batchesPath above) — this only layers
  // the status tab on top of the already-matching results.
  const filtered = batches.filter((b) => b.status === statusTab)

  async function handleSubmit(e) {
    e.preventDefault()
    if (form.class_days.length === 0) {
      setFormError('Select at least one class day.')
      return
    }
    setSubmitting(true)
    setFormError('')
    try {
      await api('/api/batches/', {
        method: 'POST',
        body: {
          name: form.name,
          course: Number(form.course),
          description: form.description,
          total_classes: Number(form.total_classes),
          fee_per_student: form.fee_per_student,
          payment_type: form.payment_type,
          start_date: form.start_date,
          class_time: form.class_time,
          class_days: form.class_days.join(','),
          meet_link: form.meet_link,
          trainer_names: joinNameList(form.trainerEntries.map((e) => e.name)),
          trainers: form.trainerEntries.filter((e) => e.trainerId).map((e) => e.trainerId),
        },
      })
      setForm(EMPTY_FORM)
      setTrainerPick(null)
      setTrainerNameInput('')
      setShowForm(false)
      await reloadBatches()
      await loadSummary()
    } catch (err) {
      setFormError(err.message)
    } finally {
      setSubmitting(false)
    }
  }

  useHeaderActions(
    <>
      <Button variant="secondary" onClick={loadSourceBreakdown}>Revenue by source</Button>
      <Button onClick={() => { setShowForm(true); setFormError('') }}>+ New batch</Button>
    </>,
    [sourceBreakdown],
  )

  return (
    <div>

      <Modal open={showSourceBreakdown} onClose={() => setShowSourceBreakdown(false)} title="Revenue by source" maxWidthClass="max-w-2xl">
        <p className="text-xs text-text-tertiary mb-3">
          Covers every enrollment across all batches. An enrollment added via the "existing student" picker (rather
          than typing a name) has no source recorded, and is grouped under "Not recorded".
        </p>
        {sourceBreakdown ? (
          <table className="table-compact">
            <thead>
              <tr>
                <th className="table-compact-head-cell">Source</th>
                <th className="table-compact-head-cell">Enrolled</th>
                <th className="table-compact-head-cell">Collected</th>
                <th className="table-compact-head-cell">Pending</th>
              </tr>
            </thead>
            <tbody>
              {sourceBreakdown.map((row) => (
                <tr key={row.source} className="table-compact-row">
                  <td className="table-compact-cell">{row.source}</td>
                  <td className="table-compact-cell tabular-nums">{row.enrolled_count}</td>
                  <td className="table-compact-cell text-success tabular-nums">₹{row.collected}</td>
                  <td className="table-compact-cell text-warning tabular-nums">₹{row.pending}</td>
                </tr>
              ))}
              {sourceBreakdown.length === 0 && (
                <tr><td colSpan={4} className="table-compact-cell text-text-tertiary">No enrollments yet.</td></tr>
              )}
            </tbody>
          </table>
        ) : <p className="text-sm text-text-tertiary">Loading…</p>}
      </Modal>

      <Alert className="mb-4">{error}</Alert>

      <div className="grid grid-cols-1 sm:grid-cols-4 gap-4 mb-6">
        <StatCard label="Batches" value={summary ? summary.batch_count : '…'} accentClass="text-navy" />
        <StatCard label="Students enrolled" value={summary ? summary.total_students : '…'} accentClass="text-navy" />
        <StatCard label="Collected" value={summary ? `₹${summary.total_collected}` : '…'} accentClass="text-success" />
        <StatCard label="Pending" value={summary ? `₹${summary.total_pending}` : '…'} accentClass="text-warning" />
      </div>

      <Modal open={showForm} onClose={() => { setShowForm(false); setFormError('') }} title="New batch" maxWidthClass="max-w-2xl">
        <form onSubmit={handleSubmit} className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <input required placeholder="Batch name (e.g. Scratch — July 2026)" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="input sm:col-span-2" />
          <SearchableSelect
            required
            placeholder="Search course…"
            value={form.course}
            onChange={(v) => setForm({ ...form, course: v })}
            loadOptions={pickerSearch.courses}
          />
          <input required type="number" min="1" placeholder="Total classes" value={form.total_classes} onChange={(e) => setForm({ ...form, total_classes: e.target.value })} className="input" />
          <input required type="number" step="0.01" min="0" placeholder="Fee per student (₹)" value={form.fee_per_student} onChange={(e) => setForm({ ...form, fee_per_student: e.target.value })} className="input" />
          <select value={form.payment_type} onChange={(e) => setForm({ ...form, payment_type: e.target.value })} className="input">
            {PAYMENT_TYPE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
          <input required type="date" value={form.start_date} onChange={(e) => setForm({ ...form, start_date: e.target.value })} className="input" />
          <input required type="time" value={form.class_time} onChange={(e) => setForm({ ...form, class_time: e.target.value })} className="input" />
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
          <div className="sm:col-span-2">
            <p className="text-sm text-text-secondary mb-1">
              Trainers (optional — any number, for split schedules or co-teaching)
            </p>
            <div className="flex gap-4 mb-2 text-sm">
              <label className="flex items-center gap-1.5">
                <input type="radio" checked={trainerMode === 'existing'} onChange={() => setTrainerMode('existing')} />
                Existing trainer
              </label>
              <label className="flex items-center gap-1.5">
                <input type="radio" checked={trainerMode === 'new'} onChange={() => setTrainerMode('new')} />
                New / helper
              </label>
            </div>
            <div className="flex gap-2 mb-2">
              {trainerMode === 'existing' ? (
                <div className="flex-1">
                  <SearchableSelect
                    placeholder="Search trainer…"
                    value={trainerPick?.id ?? ''}
                    selectedLabel={trainerPick?.name}
                    onChange={(value, option) => setTrainerPick({ id: Number(value), name: option.label })}
                    loadOptions={pickerSearch.trainers}
                  />
                </div>
              ) : (
                <input
                  placeholder="Type a name and add…"
                  value={trainerNameInput}
                  onChange={(e) => setTrainerNameInput(e.target.value)}
                  onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); addTrainerEntry() } }}
                  className="input flex-1"
                />
              )}
              <button
                type="button"
                onClick={addTrainerEntry}
                disabled={trainerMode === 'existing' ? !trainerPick : !trainerNameInput.trim()}
                className="text-sm font-medium text-primary hover:underline disabled:opacity-60 shrink-0 focus-ring"
              >
                + Add
              </button>
            </div>
            {form.trainerEntries.length > 0 && (
              <ul className="space-y-1">
                {form.trainerEntries.map((entry, i) => (
                  <li key={`${entry.trainerId ?? 'new'}-${entry.name}-${i}`} className="flex items-center justify-between text-sm bg-surface-sunken rounded px-3 py-1.5">
                    <span>
                      {entry.name}
                      {entry.trainerId && <span className="ml-2 text-xs text-primary">linked</span>}
                    </span>
                    <button type="button" onClick={() => removeTrainerEntry(i)} className="text-xs font-medium text-error hover:underline focus-ring">
                      Remove
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <input placeholder="Google Meet link (optional)" value={form.meet_link} onChange={(e) => setForm({ ...form, meet_link: e.target.value })} className="input sm:col-span-2" />
          <textarea placeholder="Description (optional)" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} className="input sm:col-span-2" rows={2} />
          <p className="sm:col-span-2 text-xs text-text-tertiary -mt-1">
            Payouts for whoever runs this batch are added afterward, on the batch's own page — one per person.
          </p>

          <Alert className="sm:col-span-2">{formError}</Alert>
          <div className="sm:col-span-2 flex justify-end gap-3">
            <Button type="button" variant="ghost" onClick={() => { setShowForm(false); setFormError('') }}>
              Cancel
            </Button>
            <Button type="submit" variant="success" disabled={submitting}>
              {submitting ? 'Saving…' : 'Save batch'}
            </Button>
          </div>
        </form>
      </Modal>

      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <input
          placeholder="Search by batch name or course…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="input max-w-sm"
        />
        <div className="flex gap-2 shrink-0">
          {['ongoing', 'completed', 'cancelled'].map((t) => (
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
              <th className="table-head-cell">Batch</th>
              <th className="table-head-cell">Course</th>
              <th className="table-head-cell">Schedule</th>
              <th className="table-head-cell">Trainers</th>
              <th className="table-head-cell">Fee/student</th>
              <th className="table-head-cell">Enrolled</th>
              <th className="table-head-cell">Status</th>
              <th className="table-head-cell">Started</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map((b, i) => (
              <tr key={b.id} className="table-row cursor-pointer" onClick={() => navigate(`/admin/batches/${b.id}`)}>
                <td className="table-cell text-text-tertiary">{i + 1}</td>
                <td className="table-cell">
                  <Link
                    to={`/admin/batches/${b.id}`}
                    onClick={(e) => e.stopPropagation()}
                    className="font-medium text-gray-700 focus-ring"
                  >
                    {b.name}
                  </Link>
                </td>
                <td className="table-cell">{b.course_name}</td>
                <td className="table-cell text-text-secondary">
                  {formatDays(b.class_days)}{b.class_time && ` · ${formatTime(b.class_time)}`}
                </td>
                <td className="table-cell text-text-secondary">
                  {b.trainer_names_list.length > 0 ? b.trainer_names_list.join(', ') : '—'}
                </td>
                <td className="table-cell tabular-nums">₹{b.fee_per_student}</td>
                <td className="table-cell tabular-nums">{b.enrolled_count}</td>
                <td className="table-cell"><Badge status={b.status} /></td>
                <td className="table-cell">{formatDate(b.start_date)}</td>
              </tr>
            ))}
            {!loading && filtered.length === 0 && (
              <tr><td colSpan={9} className="px-4 py-6 text-center text-text-tertiary">No batches found.</td></tr>
            )}
          </tbody>
        </table>
      </Card>

      {!loading && batches.length > 0 && (
        <div className="flex items-center justify-between mt-3">
          <p className="text-xs text-text-tertiary">
            Loaded {batches.length} of {batchCount} batches
            {hasMore && ' — search covers everyone; status tab only applies to what\'s loaded'}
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
    </div>
  )
}
