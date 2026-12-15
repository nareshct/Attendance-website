export const DAY_OPTIONS = [
  { code: 'MON', label: 'Mon' },
  { code: 'TUE', label: 'Tue' },
  { code: 'WED', label: 'Wed' },
  { code: 'THU', label: 'Thu' },
  { code: 'FRI', label: 'Fri' },
  { code: 'SAT', label: 'Sat' },
  { code: 'SUN', label: 'Sun' },
]

// Indexed by Date#getDay() (0 = Sunday ... 6 = Saturday).
const DAY_CODES_BY_JS_DAY = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT']

export function todayDayCode() {
  return DAY_CODES_BY_JS_DAY[new Date().getDay()]
}

// Parsed as a local calendar date (not UTC) — `new Date('YYYY-MM-DD')` parses as
// UTC midnight, which can land on the wrong day in negative-UTC-offset timezones.
export function dayCodeForDate(dateStr) {
  if (!dateStr) return null
  const [y, m, d] = dateStr.split('-').map(Number)
  return DAY_CODES_BY_JS_DAY[new Date(y, m - 1, d).getDay()]
}

// This calendar week's actual date for each day code, keyed off today's date — recomputes
// fresh on every render, so the header automatically rolls over to the next week once
// today crosses into a new Sunday, instead of needing any stored/updated state.
export function currentWeekDates() {
  const now = new Date()
  const sunday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - now.getDay())
  const dates = {}
  DAY_CODES_BY_JS_DAY.forEach((code, i) => {
    const dt = new Date(sunday.getFullYear(), sunday.getMonth(), sunday.getDate() + i)
    dates[code] = `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`
  })
  return dates
}

export function formatDays(classDays) {
  if (!classDays) return '—'
  const codes = classDays.split(',')
  return DAY_OPTIONS.filter((d) => codes.includes(d.code)).map((d) => d.label).join(', ')
}

export function formatTime(classTime) {
  if (!classTime) return ''
  const [h, m] = classTime.split(':').map(Number)
  const period = h >= 12 ? 'PM' : 'AM'
  const hour12 = h % 12 === 0 ? 12 : h % 12
  return `${hour12}:${String(m).padStart(2, '0')} ${period}`
}

// An entry's class time on a specific day — the day_time_overrides entry for that day
// if one exists, else the entry's default class_time. Mirrors
// Enrollment.effective_time_for_day() in enrollments/models.py.
export function effectiveTimeForDay(entry, day) {
  return entry.day_time_overrides?.[day] || entry.class_time
}

// 'Sat 9:00 AM–6:00 PM, Sun 9:00 AM–6:00 PM' from a Trainer.availability value, or
// 'Every day' when it's empty (unrestricted — see Trainer.is_available_at()). Only
// shows the first range per day — the editor UI only ever writes one.
export function formatAvailability(availability) {
  const entries = Object.entries(availability || {})
  if (entries.length === 0) return 'Every day'
  return DAY_OPTIONS
    .filter((d) => availability[d.code]?.[0])
    .map((d) => {
      const [start, end] = availability[d.code][0]
      return `${d.label} ${formatTime(start)}–${formatTime(end)}`
    })
    .join(', ')
}

// 'Mon, Wed, Fri at 3:00 PM, Sun at 2:00 PM' when day_time_overrides exist, else the
// plain 'Mon, Tue, Wed at 3:00 AM' form — mirrors format_schedule() in
// enrollments/services.py.
export function formatScheduleBreakdown(classDays, classTime, dayTimeOverrides) {
  const codes = (classDays || '').split(',').filter(Boolean)
  const orderedDays = DAY_OPTIONS.filter((d) => codes.includes(d.code))
  if (!dayTimeOverrides || Object.keys(dayTimeOverrides).length === 0) {
    const dayLabel = orderedDays.map((d) => d.label).join(', ')
    const timeLabel = formatTime(classTime)
    if (!timeLabel) return dayLabel
    return dayLabel ? `${dayLabel} at ${timeLabel}` : timeLabel
  }

  const groups = new Map()
  orderedDays.forEach((d) => {
    const effective = dayTimeOverrides[d.code] || classTime
    if (!groups.has(effective)) groups.set(effective, [])
    groups.get(effective).push(d.label)
  })
  return Array.from(groups.entries())
    .map(([time, labels]) => `${labels.join(', ')} at ${formatTime(time)}`)
    .join(', ')
}
