import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import Notch from './Notch'
import '../styles.css'

// Own HTML entry (electron.vite.config.ts → rollupOptions.input.notch) rather than
// a hash route: the notch window is a bare status canvas and shouldn't pull the
// main app's router in with it.

const root = document.getElementById('root')!
createRoot(root).render(
  <StrictMode>
    <Notch />
  </StrictMode>
)
