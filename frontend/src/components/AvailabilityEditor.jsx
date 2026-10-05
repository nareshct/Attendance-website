import { DAY_OPTIONS } from '../utils/schedule'

// Renders a checkbox + start/end time row per day. `value` is the Trainer.availability
// shape — {day: [[start, end]]} — one range per day for simplicity. The backend supports
// a list of ranges per day, but a single "working hours" window covers every case this
// form needs to express: "weekends only" is two checked days with a full-day range,
// "mornings on Saturday" is one checked day with a narrow range. An unchecked day is
// simply absent from `value`; an entirely empty `value` means unrestricted — see
// Trainer.is_available_at().
export function AvailabilityEditor({ value, onChange }) {
  function toggleDay(code) {
    if (code in value) {
      const { [code]: _dropped, ...rest } = value
      onChange(rest)
    } else {
      onChange({ ...value, [code]: [['09:00', '18:00']] })
    }
  }

  function setTime(code, index, time) {
    const [start, end] = value[code][0]
    onChange({ ...value, [code]: [index === 0 ? [time, end] : [start, time]] })
  }

  return (
    <div className="space-y-2">
      {DAY_OPTIONS.map((d) => {
        const range = value[d.code]?.[0]
        return (
          <div key={d.code} className="flex items-center gap-2">
            <label className="flex items-center gap-1.5 w-16 shrink-0 text-xs text-navy">
              <input type="checkbox" checked={Boolean(range)} onChange={() => toggleDay(d.code)} />
              {d.label}
            </label>
            {range && (
              <>
                <input type="time" value={range[0]} onChange={(e) => setTime(d.code, 0, e.target.value)} className="input" />
                <span className="text-xs text-text-tertiary">to</span>
                <input type="time" value={range[1]} onChange={(e) => setTime(d.code, 1, e.target.value)} className="input" />
              </>
            )}
          </div>
        )
      })}
    </div>
  )
}
