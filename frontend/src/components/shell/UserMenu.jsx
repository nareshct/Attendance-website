import { useNavigate } from 'react-router-dom'
import { Icon } from '../icons'

function initialsOf(text) {
  if (!text) return '?'
  const parts = text.trim().split(/\s+/)
  const first = parts[0]?.[0] || ''
  const last = parts.length > 1 ? parts[parts.length - 1][0] : ''
  return (first + last).toUpperCase()
}

export function UserMenu({ active, onToggle, onClose, auth, logout }) {
  const navigate = useNavigate()
  const displayName = auth.name || auth.username

  async function handleSignOut() {
    onClose()
    await logout()
    navigate('/login')
  }

  return (
    <div style={{ position: 'relative' }}>
      <button
        type="button"
        className={`avatar-btn${active ? ' is-open' : ''}`}
        onClick={onToggle}
        aria-label="Account menu"
        aria-haspopup="true"
        aria-expanded={active}
      >
        {initialsOf(displayName)}
      </button>
      {active && (
        <div className="dropdown-panel user-panel">
          <div className="user-panel-header">
            <div className="user-panel-name">{displayName}</div>
            <div className="user-panel-role">{auth.role}</div>
          </div>
          <div className="user-panel-body">
            <button type="button" className="btn-signout" onClick={handleSignOut}>
              <Icon name="log-out" size={15} />
              Sign out
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
