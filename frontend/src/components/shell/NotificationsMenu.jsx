import { useNavigate } from 'react-router-dom'
import { useNotifications } from '../../hooks/useNotifications'
import { Icon } from '../icons'

export function NotificationsMenu({ active, onToggle, onClose }) {
  const navigate = useNavigate()
  const { items, count, markRead, markAllRead } = useNotifications()

  return (
    <div style={{ position: 'relative' }}>
      <button
        type="button"
        className={`icon-btn${active ? ' is-open' : ''}`}
        onClick={onToggle}
        aria-label="Notifications"
        aria-haspopup="true"
        aria-expanded={active}
      >
        <Icon name="bell" size={18} />
        {count > 0 && <span className="notif-dot">{count > 9 ? '9+' : count}</span>}
      </button>
      {active && (
        <div className="dropdown-panel notif-panel shell-scroll">
          <div className="dropdown-header dropdown-header-row">
            <span>Notifications</span>
            {count > 0 && (
              <button type="button" className="dropdown-header-action" onClick={markAllRead}>
                Mark all read
              </button>
            )}
          </div>
          {items.length === 0 ? (
            <p className="dropdown-empty">You're all caught up.</p>
          ) : (
            items.map((item) => (
              <button
                key={item.id}
                type="button"
                className={`dropdown-item${item.is_read ? '' : ' is-unread'}`}
                onClick={() => {
                  markRead(item.id)
                  onClose()
                  if (item.link) navigate(item.link)
                }}
              >
                <div className="dropdown-item-title">{item.title}</div>
                {item.body && <div className="dropdown-item-meta">{item.body}</div>}
              </button>
            ))
          )}
        </div>
      )}
    </div>
  )
}
