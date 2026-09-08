const STYLES = {
  error: 'bg-error-tint text-error border-error-tint-border',
  warning: 'bg-warning-tint text-warning border-warning-tint-border',
  success: 'bg-success-tint text-success border-success-tint-border',
  info: 'bg-info-tint text-info border-info-tint-border',
}

const ICONS = {
  error: (
    <path
      fillRule="evenodd"
      clipRule="evenodd"
      d="M10 18a8 8 0 100-16 8 8 0 000 16zM10.75 7a.75.75 0 00-1.5 0v4a.75.75 0 001.5 0V7zM10 15a1 1 0 100-2 1 1 0 000 2z"
    />
  ),
  warning: (
    <path
      fillRule="evenodd"
      clipRule="evenodd"
      d="M9.401 3.003c.856-1.502 3.042-1.502 3.898 0l6.928 12.14c.833 1.46-.245 3.207-1.949 3.207H4.42c-1.704 0-2.782-1.747-1.949-3.206L9.4 3.003zM10 8a.75.75 0 01.75.75v3a.75.75 0 01-1.5 0v-3A.75.75 0 0110 8zm0 8a1 1 0 100-2 1 1 0 000 2z"
    />
  ),
  info: (
    <path
      fillRule="evenodd"
      clipRule="evenodd"
      d="M18 10a8 8 0 11-16 0 8 8 0 0116 0zM9 9a1 1 0 011-1h.01a1 1 0 110 2H10a1 1 0 01-1-1zm0 3a1 1 0 000 2h1a1 1 0 100-2H9z"
    />
  ),
  success: (
    <path
      fillRule="evenodd"
      clipRule="evenodd"
      d="M10 18a8 8 0 100-16 8 8 0 000 16zm3.857-9.809a.75.75 0 00-1.214-.882l-3.483 4.79-1.88-1.88a.75.75 0 10-1.06 1.061l2.5 2.5a.75.75 0 001.137-.089l4-5.5z"
    />
  ),
}

// Backend messages are often two sentences stitched into one line (what's wrong,
// then what to do about it) — that reads as a dense paragraph in a narrow alert
// box. Splitting on sentence boundaries and stacking them as separate lines turns
// it back into something scannable, with no backend change needed. A message
// with only one sentence just renders as a single line, unchanged.
function splitSentences(text) {
  return text.match(/[^.!?]+[.!?]+(?:\s+|$)/g)?.map((s) => s.trim()).filter(Boolean) ?? [text]
}

// A colored, bordered banner for page/modal-level feedback — replaces a bare
// `text-error`/`text-warning` paragraph with something that actually reads as an
// alert. Renders nothing when there's no message, so call sites can drop the
// `{error && ...}` guard and just write `<Alert>{error}</Alert>`.
export function Alert({ variant = 'error', children, className = '' }) {
  if (!children) return null
  const lines = typeof children === 'string' ? splitSentences(children) : [children]
  return (
    <div className={`flex items-start gap-2 rounded-lg border px-3 py-2.5 text-sm ${STYLES[variant]} ${className}`}>
      <svg viewBox="0 0 20 20" fill="currentColor" className="h-4 w-4 shrink-0 mt-0.5">
        {ICONS[variant]}
      </svg>
      <div className="min-w-0 space-y-0.5">
        {lines.map((line, i) => <p key={i}>{line}</p>)}
      </div>
    </div>
  )
}
