import 'dockview-react/dist/styles/dockview.css'
import './index.css'

import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import { TerminalShell } from './shell/TerminalShell'

const container = document.getElementById('root')
if (container === null) {
  throw new Error('root element missing')
}

createRoot(container).render(
  <StrictMode>
    <TerminalShell />
  </StrictMode>,
)
