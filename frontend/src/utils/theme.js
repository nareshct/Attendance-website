const THEME_COOKIE = 'theme'

export function readThemeCookie() {
  const match = document.cookie.match(/(?:^|;\s*)theme=(dark|light)/)
  return match ? match[1] : null
}

export function writeThemeCookie(theme) {
  document.cookie = `${THEME_COOKIE}=${theme}; path=/; max-age=31536000; SameSite=Lax`
}

export function resolveInitialTheme() {
  return readThemeCookie() || (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')
}

export function applyTheme(theme) {
  document.documentElement.setAttribute('data-theme', theme)
  writeThemeCookie(theme)
}
