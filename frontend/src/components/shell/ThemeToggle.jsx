import { useState } from 'react'
import { applyTheme, resolveInitialTheme } from '../../utils/theme'
import { Icon } from '../icons'

export function ThemeToggle() {
  const [theme, setTheme] = useState(resolveInitialTheme)

  function toggle() {
    const next = theme === 'dark' ? 'light' : 'dark'
    applyTheme(next)
    setTheme(next)
  }

  return (
    <button
      type="button"
      className="icon-btn"
      onClick={toggle}
      aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
    >
      <Icon name={theme === 'dark' ? 'sun' : 'moon'} size={18} />
    </button>
  )
}
