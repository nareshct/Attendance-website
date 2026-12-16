import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useApi } from '../../hooks/useApi'
import { Icon } from '../icons'

const TYPE_ROUTES = {
  student: (id) => `/admin/students/${id}`,
  trainer: (id) => `/admin/trainers/${id}`,
  client: (id) => `/admin/clients/${id}`,
}

const TYPE_LABELS = {
  student: 'Student',
  trainer: 'Trainer',
  client: 'Client',
}

// Admin-only — backs onto /api/search/ (IsAdmin), see config/views.py SearchView.
// Exposes `focus()` via ref so the shell's global Ctrl+K shortcut can jump here.
export const TopbarSearch = forwardRef(function TopbarSearch({ active, onActivate, onDeactivate }, ref) {
  const api = useApi()
  const navigate = useNavigate()
  const [query, setQuery] = useState('')
  const [results, setResults] = useState([])
  const inputRef = useRef(null)

  useImperativeHandle(ref, () => ({
    focus: () => inputRef.current?.focus(),
  }))

  useEffect(() => {
    if (query.trim().length < 2) {
      setResults([])
      return
    }
    const handle = setTimeout(() => {
      api(`/api/search/?q=${encodeURIComponent(query.trim())}`).then(setResults).catch(() => {})
    }, 250)
    return () => clearTimeout(handle)
  }, [query, api])

  function goTo(result) {
    setQuery('')
    setResults([])
    onDeactivate()
    navigate(TYPE_ROUTES[result.type](result.id))
  }

  const showDropdown = active && query.trim().length >= 2

  return (
    <div className="topbar-search">
      <div className="search-input-wrap">
        <span className="search-icon">
          <Icon name="search" size={15} />
        </span>
        <input
          ref={inputRef}
          type="text"
          placeholder="Search students, trainers, clients…"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value)
            onActivate()
          }}
          onFocus={onActivate}
          onKeyDown={(e) => {
            if (e.key === 'Escape') onDeactivate()
          }}
          className="search-input"
        />
        {!query && <kbd className="search-kbd">Ctrl K</kbd>}
      </div>
      {showDropdown && (
        <div className="dropdown-panel search-dropdown shell-scroll">
          {results.length === 0 ? (
            <p className="dropdown-empty">No matches.</p>
          ) : (
            results.map((r) => (
              <button
                key={`${r.type}-${r.id}`}
                type="button"
                onClick={() => goTo(r)}
                className="dropdown-item"
              >
                <div className="dropdown-item-title">{r.label}</div>
                <div className="dropdown-item-meta">
                  {TYPE_LABELS[r.type]} · {r.sublabel}
                </div>
              </button>
            ))
          )}
        </div>
      )}
    </div>
  )
})
