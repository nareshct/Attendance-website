import { useEffect, useRef, useState } from 'react'
import { Icon } from '../icons'
import { NotificationsMenu } from './NotificationsMenu'
import { ThemeToggle } from './ThemeToggle'
import { TopbarSearch } from './TopbarSearch'
import { UserMenu } from './UserMenu'

export function Topbar({ collapsed, onToggleRail, auth, logout }) {
  const [openMenu, setOpenMenu] = useState(null) // 'search' | 'notif' | 'user' | null
  const rootRef = useRef(null)
  const searchRef = useRef(null)

  useEffect(() => {
    function handlePointerDown(e) {
      if (rootRef.current && !rootRef.current.contains(e.target)) setOpenMenu(null)
    }
    function handleKeyDown(e) {
      if (e.key === 'Escape') setOpenMenu(null)
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setOpenMenu('search')
        searchRef.current?.focus()
      }
    }
    document.addEventListener('mousedown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [])

  return (
    <div className="topbar" ref={rootRef}>
      <button
        type="button"
        className="icon-btn topbar-menu-btn"
        onClick={onToggleRail}
        aria-label={collapsed ? 'Expand navigation' : 'Collapse navigation'}
      >
        <Icon name="menu" size={18} />
      </button>

      {auth.role === 'admin' && (
        <TopbarSearch
          ref={searchRef}
          active={openMenu === 'search'}
          onActivate={() => setOpenMenu('search')}
          onDeactivate={() => setOpenMenu(null)}
        />
      )}

      <div className="topbar-spacer" />

      <div className="topbar-actions">
        <NotificationsMenu
          active={openMenu === 'notif'}
          onToggle={() => setOpenMenu((m) => (m === 'notif' ? null : 'notif'))}
          onClose={() => setOpenMenu(null)}
        />
        <ThemeToggle />
        <UserMenu
          active={openMenu === 'user'}
          onToggle={() => setOpenMenu((m) => (m === 'user' ? null : 'user'))}
          onClose={() => setOpenMenu(null)}
          auth={auth}
          logout={logout}
        />
      </div>
    </div>
  )
}
