import { formatDate } from '../utils/date'
import { DAY_OPTIONS, dayCodeForDate, effectiveTimeForDay, formatTime } from '../utils/schedule'

const SCHEDULE_DAYS = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT']
  .map((code) => DAY_OPTIONS.find((d) => d.code === code))

// Full 24-hour range (7 AM through 11 PM, then wrapping to 12 AM - 6 AM), in display order.
const ALL_HOURS = [...Array.from({ length: 17 }, (_, i) => i + 7), ...Array.from({ length: 7 }, (_, i) => i)]
// Default visible range — no coaching center runs classes at 2 AM, so the middle-of-the-night
// rows are only shown if a class is actually scheduled there (see hours below).
const BUSINESS_HOURS = new Set(Array.from({ length: 15 }, (_, i) => i + 7)) // 7 AM - 9 PM

// The header shows this actual calendar week's date under each day name — the grid
// itself is a recurring pattern (same every week for an ongoing enrollment), but
// pairing it with real dates makes it unambiguous which "Wed" a one-time demo class
// (see below) falls on, and generally grounds the recurring view in "this week."
function currentWeekDates() {
  const now = new Date()
  const sunday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - now.getDay())
  const dates = {}
  SCHEDULE_DAYS.forEach((d, i) => {
    const dt = new Date(sunday.getFullYear(), sunday.getMonth(), sunday.getDate() + i)
    dates[d.code] = `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`
  })
  return dates
}

// A demo class is a one-time dated slot, not a recurring weekly class like an ongoing
// enrollment — it's placed in the grid on the weekday its date falls on (so the trainer
// sees it alongside their recurring classes), tagged isDemo so it renders distinctly and
// carries its exact date (a weekday cell is otherwise assumed to repeat every week).
// Only still-undecided, not-yet-passed ones are shown — a declined/enrolled demo, or one
// whose date has already gone by, isn't "upcoming" anymore.
function buildScheduleGrid(enrollments, demoClasses) {
  const grid = {}
  DAY_OPTIONS.forEach((d) => { grid[d.code] = {} })
  const todayStr = new Date().toISOString().slice(0, 10)

  enrollments
    .filter((e) => e.status === 'ongoing' && e.class_time && e.class_days)
    .forEach((e) => {
      e.class_days.split(',').forEach((day) => {
        if (!grid[day]) return
        // Each day resolves its own effective time (a day_time_overrides entry if one
        // exists for it, else e.class_time) — days of the same enrollment can land in
        // different hour rows once overrides are involved, not just one shared row.
        const time = effectiveTimeForDay(e, day)
        const hour = Number(time.split(':')[0])
        if (!grid[day][hour]) grid[day][hour] = []
        grid[day][hour].push({
          key: `e-${e.id}-${day}`, student_name: e.student_name, course_name: e.course_name, time, isDemo: false,
        })
      })
    })

  demoClasses
    .filter((d) => d.status === 'scheduled' && d.date >= todayStr && d.time)
    .forEach((d) => {
      const day = dayCodeForDate(d.date)
      if (!grid[day]) return
      const hour = Number(d.time.split(':')[0])
      if (!grid[day][hour]) grid[day][hour] = []
      grid[day][hour].push({
        key: `d-${d.id}`, student_name: d.student_name, course_name: d.course_name, time: d.time, isDemo: true, date: d.date,
      })
    })

  // The row groups everything in the same hour together (e.g. 1:00 and 1:30 both
  // land in the "1 PM" row — see the per-entry time label below) — sort by exact
  // start time within it so a row with a half-hour class isn't in a random order.
  Object.values(grid).forEach((byHour) => {
    Object.values(byHour).forEach((entries) => entries.sort((a, b) => a.time.localeCompare(b.time)))
  })
  return grid
}

export function WeeklyScheduleGrid({ enrollments, demoClasses = [] }) {
  const scheduleGrid = buildScheduleGrid(enrollments, demoClasses)
  const hoursWithEntries = new Set()
  Object.values(scheduleGrid).forEach((byHour) => Object.keys(byHour).forEach((h) => hoursWithEntries.add(Number(h))))
  const HOURS = ALL_HOURS.filter((h) => BUSINESS_HOURS.has(h) || hoursWithEntries.has(h))
  const weekDates = currentWeekDates()

  return (
    <table className="w-full table-fixed text-xs border-2 border-gray-400 border-collapse">
      <thead>
        <tr>
          <th className="w-20 px-2 py-2 text-center whitespace-nowrap border-2 border-gray-400 font-semibold bg-amber-100 text-amber-800">Time</th>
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
              const entries = scheduleGrid[d.code]?.[h] || []
              return (
                <td key={d.code} className="px-2 py-1.5 align-top border-2 border-gray-400 text-center">
                  {entries.map((e) => (
                    <div
                      key={e.key}
                      className={`rounded px-1.5 py-1 mb-1 leading-tight ${e.isDemo ? 'bg-violet-100 text-violet-700' : 'bg-emerald-100 text-emerald-700'}`}
                    >
                      {e.student_name}
                      <div className={`text-[10px] ${e.isDemo ? 'text-violet-600' : 'text-emerald-600'}`}>
                        {e.isDemo ? `Demo · ${formatDate(e.date)} · ${formatTime(e.time)}` : `${e.course_name} · ${formatTime(e.time)}`}
                      </div>
                    </div>
                  ))}
                </td>
              )
            })}
          </tr>
        ))}
      </tbody>
    </table>
  )
}
