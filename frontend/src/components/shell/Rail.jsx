import { NavLink } from 'react-router-dom'
import { Icon } from '../icons'

export function Rail({ navItems }) {
  return (
    <aside className="rail shell-scroll" aria-label="Primary navigation">
      <nav className="rail-nav">
        {navItems.map((item) => (
          <NavLink
            key={item.to}
            to={item.to}
            end={item.end}
            className={({ isActive }) => `rail-item${isActive ? ' is-active' : ''}`}
          >
            <Icon name={item.icon} size={18} />
            <span className="rail-label">{item.label}</span>
          </NavLink>
        ))}
      </nav>
    </aside>
  )
}
