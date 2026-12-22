export const LAYOUT_STORAGE_KEY = 'imt.dock.layout'
export const LAYOUT_SCHEMA_VERSION = 1

export interface StorageLike {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
  removeItem(key: string): void
}

interface StoredLayout {
  version: number
  layout: unknown
}

function defaultStorage(): StorageLike | null {
  if (typeof localStorage === 'undefined') {
    return null
  }
  return localStorage
}

export function clearDockLayout(storage?: StorageLike): void {
  const store = storage ?? defaultStorage()
  if (store === null) {
    return
  }
  try {
    store.removeItem(LAYOUT_STORAGE_KEY)
  } catch {
    // Storage unavailable; nothing to clear.
  }
}

export function loadDockLayout<T>(storage?: StorageLike): T | null {
  const store = storage ?? defaultStorage()
  if (store === null) {
    return null
  }
  let raw: string | null
  try {
    raw = store.getItem(LAYOUT_STORAGE_KEY)
  } catch {
    return null
  }
  if (raw === null) {
    return null
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    clearDockLayout(store)
    return null
  }
  if (
    typeof parsed !== 'object' ||
    parsed === null ||
    !('version' in parsed) ||
    !('layout' in parsed)
  ) {
    clearDockLayout(store)
    return null
  }
  const stored = parsed as StoredLayout
  if (
    stored.version !== LAYOUT_SCHEMA_VERSION ||
    typeof stored.layout !== 'object' ||
    stored.layout === null
  ) {
    clearDockLayout(store)
    return null
  }
  return stored.layout as T
}

export function saveDockLayout<T>(layout: T, storage?: StorageLike): void {
  const store = storage ?? defaultStorage()
  if (store === null) {
    return
  }
  const payload: StoredLayout = {
    version: LAYOUT_SCHEMA_VERSION,
    layout,
  }
  try {
    store.setItem(LAYOUT_STORAGE_KEY, JSON.stringify(payload))
  } catch {
    // Quota or private-mode failure; layout persistence is best effort.
  }
}
