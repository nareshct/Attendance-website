import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// https://vite.dev/config/
export default defineConfig(({ command, mode }) => {
  const env = loadEnv(mode, process.cwd(), '')

  // VITE_API_BASE_URL is baked into the bundle at build time (see src/api/client.js) —
  // if it's unset, every fetch() silently targets "undefined/api/..." instead of
  // failing loudly, so a production build without it must not be allowed to succeed.
  // An empty string is a deliberate, valid value (not "unset") — it means "same
  // origin as the frontend", i.e. relative paths like "/api/...", which is the
  // normal case when Django serves both the API and the built frontend itself
  // (PythonAnywhere) rather than them living on two different hosts (Vercel+Render).
  if (command === 'build' && env.VITE_API_BASE_URL === undefined) {
    throw new Error(
      'VITE_API_BASE_URL is not set. Set it to your API\'s URL if it\'s on a different ' +
      'host (Vercel/Netlify/etc.), or to an empty string if the backend serves this ' +
      'same build itself (PythonAnywhere) — see backend/README-DEPLOY-PYTHONANYWHERE.md.',
    )
  }

  return {
    plugins: [react(), tailwindcss()],
    server: {
      port: 5173,
    },
  }
})
