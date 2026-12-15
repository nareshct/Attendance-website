import { useEffect, useMemo, useState } from 'react'
import { Alert } from '../../components/Alert'
import { Card } from '../../components/Card'
import { SearchableSelect } from '../../components/SearchableSelect'
import { useApi } from '../../hooks/useApi'
import { usePickerSearch } from '../../hooks/usePickerSearch'
import { formatDate } from '../../utils/date'
import { DAY_OPTIONS, currentWeekDates, formatTime } from '../../utils/schedule'

const SCHEDULE_DAYS = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT']
  .map((code) => DAY_OPTIONS.find((d) => d.code === code))

// Fixed categorical order (blue, green, magenta, yellow, aqua, orange, violet, red),
// extended with more hues for centers with more trainers than the base palette covers.
// Cycles past that point rather than capping, since every trainer needs its own color
// here (there's no "Other" bucket to fold extras into).
const TRAINER_COLORS = [
  { bg: 'bg-blue-100', text: 'text-blue-700', sub: 'text-blue-600' },
  { bg: 'bg-emerald-100', text: 'text-emerald-700', sub: 'text-emerald-600' },
  { bg: 'bg-pink-100', text: 'text-pink-700', sub: 'text-pink-600' },
  { bg: 'bg-amber-100', text: 'text-amber-700', sub: 'text-amber-600' },
  { bg: 'bg-teal-100', text: 'text-teal-700', sub: 'text-teal-600' },
  { bg: 'bg-orange-100', text: 'text-orange-700', sub: 'text-orange-600' },
  { bg: 'bg-violet-100', text: 'text-violet-700', sub: 'text-violet-600' },
  { bg: 'bg-red-100', text: 'text-red-700', sub: 'text-red-600' },
  { bg: 'bg-cyan-100', text: 'text-cyan-700', sub: 'text-cyan-600' },
  { bg: 'bg-lime-100', text: 'text-lime-700', sub: 'text-lime-600' },
  { bg: 'bg-fuchsia-100', text: 'text-fuchsia-700', sub: 'text-fuchsia-600' },
  { bg: 'bg-indigo-100', text: 'text-indigo-700', sub: 'text-indigo-600' },
  { bg: 'bg-rose-100', text: 'text-rose-700', sub: 'text-rose-600' },
  { bg: 'bg-sky-100', text: 'text-sky-700', sub: 'text-sky-600' },
]

// Full 24-hour range (7 AM through 11 PM, then wrapping to 12 AM - 6 AM), in display
// order — mirrors WeeklyScheduleGrid.jsx's own range (the per-trainer grid on the
// trainer detail page), same reasoning: no coaching center runs classes at 2 AM, so
// the middle-of-the-night rows only show up if something's actually scheduled there.
const ALL_HOURS = [...Array.from({ length: 17 }, (_, i) => i + 7), ...Array.from({ length: 7 }, (_, i) => i)]
const BUSINESS_HOURS = new Set(Array.from({ length: 15 }, (_, i) => i + 7)) // 7 AM - 9 PM

// Rows from /api/admin-schedule/ already come pre-flattened — one row per (enrollment x
// class day) with its effective time already resolved server-side, plus one row per
// upcoming demo class — so this only needs to bucket by day/hour, not re-derive
// per-day times the way WeeklyScheduleGrid.jsx's buildScheduleGrid() does for raw
// enrollment/demo-class objects.
function buildGrid(rows) {
  const grid = {}
  DAY_OPTIONS.forEach((d) => { grid[d.code] = {} })
  rows.forEach((row, i) => {
    if (!grid[row.day]) return
    const hour = Number(row.time.split(':')[0])
    if (!grid[row.day][hour]) grid[row.day][hour] = []
    grid[row.day][hour].push({ key: `${row.is_demo ? 'd' : 'e'}-${i}`, ...row })
  })
  Object.values(grid).forEach((byHour) => {
    Object.values(byHour).forEach((entries) => entries.sort((a, b) => a.time.localeCompare(b.time)))
  })
  return grid
}

export default function SchedulePage() {
  const api = useApi()
  const pickerSearch = usePickerSearch()
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [trainerFilter, setTrainerFilter] = useState('')

  useEffect(() => {
    api('/api/admin-schedule/')
      .then(setRows)
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false))
  }, [api])

  const trainerColors = useMemo(() => {
    const ids = [...new Set(rows.map((r) => r.trainer_id))].sort((a, b) => a - b)
    return new Map(ids.map((id, i) => [id, TRAINER_COLORS[i % TRAINER_COLORS.length]]))
  }, [rows])

  const filteredRows = trainerFilter ? rows.filter((r) => String(r.trainer_id) === trainerFilter) : rows
  const grid = useMemo(() => buildGrid(filteredRows), [filteredRows])
  const weekDates = currentWeekDates()
  const hoursWithEntries = new Set()
  Object.values(grid).forEach((byHour) => Object.keys(byHour).forEach((h) => hoursWithEntries.add(Number(h))))
  const HOURS = ALL_HOURS.filter((h) => BUSINESS_HOURS.has(h) || hoursWithEntries.has(h))

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-2xl font-semibold text-navy">Schedule</h1>
      </div>

      <Alert className="mb-4">{error}</Alert>

      <div className="mb-4 max-w-sm">
        <SearchableSelect
          placeholder="All trainers"
          value={trainerFilter}
          onChange={setTrainerFilter}
          loadOptions={(q) =>
            pickerSearch.trainers(q, { status: '' }).then((ts) => (q ? ts : [{ value: '', label: 'All trainers' }, ...ts]))
          }
        />
      </div>

      {loading ? (
        <p className="text-text-tertiary text-sm">Loading…</p>
      ) : (
        <Card className="p-0 overflow-x-auto">
          <table className="w-full table-fixed text-xs border-2 border-gray-400 border-collapse">
            <thead>
              <tr>
                <th className="w-20 px-2 py-2 text-center whitespace-nowrap border-2 border-gray-400 font-semibold bg-amber-100 text-amber-800">
                  Time
                </th>
                {SCHEDULE_DAYS.map((d) => (
                  <th key={d.code} className="px-2 py-2 text-center border-2 border-gray-400 font-semibold bg-blue-100 text-blue-800">
                    <div>{d.label}</div>
                    <div className="text-[10px] font-normal text-blue-600">{formatDate(weekDates[d.code]).slice(0, 5)}</div>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {HOURS.map((h) => (
                <tr key={h}>
                  <td className="px-2 py-1.5 text-center text-amber-700 bg-amber-50 font-medium whitespace-nowrap border-2 border-gray-400">
                    {formatTime(`${String(h).padStart(2, '0')}:00`)}
                  </td>
                  {SCHEDULE_DAYS.map((d) => {
                    const entries = grid[d.code]?.[h] || []
                    return (
                      <td key={d.code} className="px-2 py-1.5 align-top border-2 border-gray-400 text-center">
                        {entries.map((e) => {
                          const color = trainerColors.get(e.trainer_id) || TRAINER_COLORS[0]
                          return (
                            <div
                              key={e.key}
                              className={`rounded px-1.5 py-1 mb-1 leading-tight text-left ${color.bg} ${color.text}`}
                            >
                              <div className="font-medium">{e.trainer_name}</div>
                              {e.student_name}
                              <div className={`text-[10px] ${color.sub}`}>
                                {e.is_demo ? `Demo · ${e.course_name} · ${formatTime(e.time)}` : `${e.course_name} · ${formatTime(e.time)}`}
                              </div>
                            </div>
                          )
                        })}
                      </td>
                    )
                  })}
                </tr>
              ))}
              {HOURS.length === 0 && (
                <tr><td colSpan={8} className="px-4 py-6 text-center text-text-tertiary">No classes scheduled.</td></tr>
              )}
            </tbody>
          </table>
        </Card>
      )}
    </div>
  )
}
