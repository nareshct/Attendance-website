import { useMemo, useState } from 'react'
import { Outlet, useLocation } from 'react-router-dom'
import { HeaderActionsContext } from '../context/header-actions-context-object'
import { useAuth } from '../hooks/useAuth'
import { Rail } from './shell/Rail'
import { Topbar } from './shell/Topbar'

function activeNavLabel(navItems, pathname, fallback) {
  const matches = navItems.filter((item) =>
    item.end ? pathname === item.to : pathname === item.to || pathname.startsWith(`${item.to}/`),
  )
  if (matches.length === 0) return fallback
  // Longest `to` wins, so a detail route like /admin/students/:id resolves to
  // "Students" rather than a shorter sibling prefix accidentally matching.
  return matches.sort((a, b) => b.to.length - a.to.length)[0].label
}

// Same 900px breakpoint the shell stylesheet already uses to hide the topbar
// search box — below it, the fixed 208px rail eats too much of a phone-width
// screen to default to open.
const NARROW_SCREEN_QUERY = '(max-width: 900px)'

export default function Layout({ title, navItems }) {
  const { auth, logout } = useAuth()
  const location = useLocation()
  const [collapsed, setCollapsed] = useState(
    () => typeof window !== 'undefined' && window.matchMedia(NARROW_SCREEN_QUERY).matches,
  )
  const [actions, setActions] = useState(null)

  const pageTitle = useMemo(
    () => activeNavLabel(navItems, location.pathname, title),
    [navItems, location.pathname, title],
  )

  // Pages that want a header action call useHeaderActions(node, deps), which
  // clears itself (setActions(null)) on unmount — i.e. exactly when React
  // Router unmounts the old route element on navigation — so a page that
  // doesn't call it never inherits the previous page's stale button.
  const headerActionsCtx = useMemo(() => ({ setActions }), [])

  return (
    <div className={`app-shell${collapsed ? ' nav-collapsed' : ''}`}>
      <Rail navItems={navItems} />
      <Topbar collapsed={collapsed} onToggleRail={() => setCollapsed((c) => !c)} auth={auth} logout={logout} />
      <div className="content shell-scroll">
        <div className="content-header">
          <h2>{pageTitle}</h2>
          <div className="topbar-spacer" />
          <div className="content-header-actions">{actions}</div>
        </div>
        <div className="content-body">
          <HeaderActionsContext.Provider value={headerActionsCtx}>
            <Outlet />
          </HeaderActionsContext.Provider>
        </div>
      </div>
    </div>
  )
}
