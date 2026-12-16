import { useContext, useEffect } from 'react'
import { HeaderActionsContext } from '../context/header-actions-context-object'

// Lets a page push its header-row action button(s) up into the shell's
// content-header (see Layout.jsx), instead of rendering its own title+button
// row that would duplicate the header's nav-derived page title. `deps` works
// like useEffect's dependency array — pass [] for a static action, or include
// whatever state the action's onClick/disabled reads.
export function useHeaderActions(node, deps = []) {
  const { setActions } = useContext(HeaderActionsContext)
  useEffect(() => {
    setActions(node)
    return () => setActions(null)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)
}
