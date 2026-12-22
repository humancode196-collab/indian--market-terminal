import { create } from 'zustand'

export const LINK_GROUPS = ['none', 'amber', 'cyan', 'magenta'] as const

export type LinkGroup = (typeof LINK_GROUPS)[number]

export const LINK_GROUP_COLORS: Record<LinkGroup, string> = {
  none: '#262626',
  amber: '#FF9900',
  cyan: '#22D3EE',
  magenta: '#E879F9',
}

export interface LinkStoreState {
  groups: Record<string, LinkGroup>
  setGroup: (panelId: string, group: LinkGroup) => void
  clearPanel: (panelId: string) => void
  reset: () => void
}

export const useLinkStore = create<LinkStoreState>()((set) => ({
  groups: {},
  setGroup: (panelId, group) => {
    set((state) => ({
      groups: { ...state.groups, [panelId]: group },
    }))
  },
  clearPanel: (panelId) => {
    set((state) => {
      const next = { ...state.groups }
      delete next[panelId]
      return { groups: next }
    })
  },
  reset: () => {
    set({ groups: {} })
  },
}))

export const selectLinkGroup =
  (panelId: string) =>
  (state: LinkStoreState): LinkGroup =>
    state.groups[panelId] ?? 'none'
