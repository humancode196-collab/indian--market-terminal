import {
  DockviewReact,
  type DockviewApi,
  type DockviewReadyEvent,
  type IDockviewPanelProps,
  type SerializedDockview,
} from 'dockview-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'

import { isStale, useQuoteStore } from '../data/quoteStore'
import { marketWs } from '../data/wsClient'
import { WatchlistPanel } from '../modules/watchlist/WatchlistPanel'
import { WeiPanel } from '../modules/wei/WeiPanel'
import { ScannerPanel } from '../modules/scanner/ScannerPanel'
import { BacktestPanel } from '../modules/backtest/BacktestPanel'
import { FilingsPanel } from '../modules/filings/FilingsPanel'
import { CommandBar } from './CommandBar'
import { type ModuleFunction, type ParsedCommand } from './commandParser'
import { clearDockLayout, loadDockLayout, saveDockLayout } from './dockLayout'
import {
  LINK_GROUPS,
  LINK_GROUP_COLORS,
  selectLinkGroup,
  useLinkStore,
  type LinkGroup,
} from './linkStore'
import { TickerTape } from './TickerTape'

function envString(key: string): string | undefined {
  const value: unknown = import.meta.env[key]
  return typeof value === 'string' && value.length > 0 ? value : undefined
}

const DATA_MODE = envString('VITE_DATA_MODE') ?? 'mock'

const PANEL_COMPONENTS: Record<
  string,
  React.FunctionComponent<IDockviewPanelProps>
> = {
  wei: function WeiDockPanel(props: IDockviewPanelProps) {
    return (
      <PanelFrame panelId={props.api.id}>
        <WeiPanel />
      </PanelFrame>
    )
  },
  watchlist: function WatchlistDockPanel(props: IDockviewPanelProps) {
    const instrumentId =
      typeof props.params?.instrumentId === 'string'
        ? props.params.instrumentId
        : null
    return (
      <PanelFrame panelId={props.api.id}>
        <WatchlistPanel initialInstrumentId={instrumentId} />
      </PanelFrame>
    )
  },
  scanner: function ScannerDockPanel(props: IDockviewPanelProps) {
    return (
      <PanelFrame panelId={props.api.id}>
        <ScannerPanel />
      </PanelFrame>
    )
  },
  backtest: function BacktestDockPanel(props: IDockviewPanelProps) {
    return (
      <PanelFrame panelId={props.api.id}>
        <BacktestPanel />
      </PanelFrame>
    )
  },
  filings: function FilingsDockPanel(props: IDockviewPanelProps) {
    return (
      <PanelFrame panelId={props.api.id}>
        <FilingsPanel />
      </PanelFrame>
    )
  },
}

function PanelFrame({
  panelId,
  children,
}: {
  panelId: string
  children: ReactNode
}) {
  const group = useLinkStore(selectLinkGroup(panelId))
  const setGroup = useLinkStore((state) => state.setGroup)
  return (
    <div
      className="flex h-full flex-col bg-[#0A0A0A]"
      style={{ borderLeft: `2px solid ${LINK_GROUP_COLORS[group]}` }}
    >
      <div className="flex items-center justify-end gap-1 border-b border-[#262626] px-2 py-0.5 text-[10px] uppercase text-neutral-500">
        <span>Link</span>
        {LINK_GROUPS.map((candidate: LinkGroup) => (
          <button
            key={candidate}
            type="button"
            title={candidate}
            aria-label={`Link group ${candidate}`}
            onClick={() => setGroup(panelId, candidate)}
            className={`h-3 w-3 rounded-full border ${
              group === candidate
                ? 'border-white'
                : 'border-transparent opacity-60'
            }`}
            style={{ backgroundColor: LINK_GROUP_COLORS[candidate] }}
          />
        ))}
      </div>
      <div className="min-h-0 flex-1 overflow-hidden">{children}</div>
    </div>
  )
}

const IMPLEMENTED_FUNCTIONS: Partial<Record<ModuleFunction, string>> = {
  WEI: 'wei',
  WATCHLIST: 'watchlist',
  SCANNER: 'scanner',
  BACKTEST: 'backtest',
  FILINGS: 'filings',
}

function panelTarget(command: ParsedCommand): {
  id: string
  component: string
  title: string
} | null {
  if (!command.instrumentId) {
    if (command.function === 'WEI') {
      return { id: 'wei', component: 'wei', title: 'WEI · Market Monitor' }
    }
    if (command.function === 'WATCHLIST') {
      return { id: 'watchlist', component: 'watchlist', title: 'Watchlist' }
    }
    if (command.function === 'SCANNER') {
      return { id: 'scanner', component: 'scanner', title: 'Scanners' }
    }
    if (command.function === 'BACKTEST') {
      return { id: 'backtest', component: 'backtest', title: 'Backtest' }
    }
    if (command.function === 'FILINGS') {
      return { id: 'filings', component: 'filings', title: 'News & Filings' }
    }
    return null
  }
  const component = IMPLEMENTED_FUNCTIONS[command.function]
  if (component === undefined) {
    return null
  }
  const suffix = command.instrumentId.replace(/[^A-Za-z0-9&-]/g, '_')
  if (component === 'wei') {
    return { id: 'wei', component, title: 'WEI · Market Monitor' }
  }
  return {
    id: `watchlist:${suffix}`,
    component,
    title: `Watchlist · ${command.ticker ?? command.instrumentId}`,
  }
}

export function TerminalShell() {
  const apiRef = useRef<DockviewApi | null>(null)
  const layoutListenerRef = useRef<{ dispose: () => void } | null>(null)
  const [stale, setStale] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const [connection, setConnection] = useState(
    useQuoteStore.getState().connection,
  )
  const lastHeartbeatAt = useQuoteStore((state) => state.lastHeartbeatAt)

  useEffect(() => {
    marketWs.start()
    const unsubscribe = useQuoteStore.subscribe((state, previous) => {
      if (state.connection !== previous.connection) {
        setConnection(state.connection)
      }
    })
    return () => {
      unsubscribe()
      marketWs.stop()
    }
  }, [])

  useEffect(() => {
    setStale(isStale(lastHeartbeatAt))
    const timer = window.setInterval(() => {
      setStale(isStale(useQuoteStore.getState().lastHeartbeatAt))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [lastHeartbeatAt])

  const persistLayout = (api: DockviewApi) => {
    layoutListenerRef.current?.dispose()
    layoutListenerRef.current = api.onDidLayoutChange(() =>
      saveDockLayout(api.toJSON()),
    )
    saveDockLayout(api.toJSON())
  }

  const handleReady = (event: DockviewReadyEvent) => {
    const api = event.api
    apiRef.current = api
    const stored = loadDockLayout<SerializedDockview>()
    if (stored !== null) {
      try {
        api.fromJSON(stored)
        persistLayout(api)
        return
      } catch {
        clearDockLayout()
      }
    }
    api.addPanel({ id: 'wei', component: 'wei', title: 'WEI · Market Monitor' })
    api.addPanel({
      id: 'watchlist',
      component: 'watchlist',
      title: 'Watchlist',
      position: { referencePanel: 'wei', direction: 'right' },
    })
    api.addPanel({
      id: 'scanner',
      component: 'scanner',
      title: 'Scanners',
      position: { referencePanel: 'watchlist', direction: 'right' },
    })
    api.addPanel({
      id: 'backtest',
      component: 'backtest',
      title: 'Backtest',
      position: { referencePanel: 'scanner', direction: 'below' },
    })
    api.addPanel({
      id: 'filings',
      component: 'filings',
      title: 'News & Filings',
      position: { referencePanel: 'backtest', direction: 'below' },
    })
    persistLayout(api)
  }

  const executeCommand = (command: ParsedCommand, replace: boolean) => {
    const api = apiRef.current
    if (!api) {
      return
    }
    const target = panelTarget(command)
    if (target === null) {
      setNotice(`${command.function} is not available yet`)
      return
    }
    setNotice(null)
    const existing = api.getPanel(target.id)
    if (existing) {
      existing.api.setActive()
      return
    }
    if (replace) {
      const active = api.activePanel
      if (active !== undefined) {
        api.removePanel(active)
      }
    }
    if (api.getPanel(target.id) === undefined) {
      api.addPanel({
        id: target.id,
        component: target.component,
        title: target.title,
        params: { instrumentId: command.instrumentId },
      })
    }
  }

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-[#0A0A0A] font-mono text-neutral-200">
      <header className="flex items-center gap-3 border-b border-[#262626] bg-[#0d0d0d] px-2 py-1">
        <div className="whitespace-nowrap text-xs font-bold tracking-wider text-[#FF9900]">
          INDIAN MARKETS TERMINAL
        </div>
        <CommandBar onExecute={executeCommand} />
        <div className="flex items-center gap-2 whitespace-nowrap text-[10px] uppercase">
          {DATA_MODE !== 'live' && (
            <span className="border border-[#FF9900] px-1 text-[#FF9900]">
              MOCK
            </span>
          )}
          {stale && (
            <span className="border border-rose-500 px-1 text-rose-400">
              STALE
            </span>
          )}
          <span className="text-neutral-500">{connection}</span>
        </div>
      </header>
      {notice !== null && (
        <div className="border-b border-[#262626] bg-[#111111] px-2 py-1 text-xs text-neutral-400">
          {notice}
        </div>
      )}
      <TickerTape />
      <main className="min-h-0 flex-1">
        <DockviewReact
          className="dockview-theme-dark"
          components={PANEL_COMPONENTS}
          onReady={handleReady}
        />
      </main>
    </div>
  )
}
