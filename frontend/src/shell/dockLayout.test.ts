import { describe, expect, it } from 'vitest'

import {
  LAYOUT_SCHEMA_VERSION,
  LAYOUT_STORAGE_KEY,
  clearDockLayout,
  loadDockLayout,
  saveDockLayout,
  type StorageLike,
} from './dockLayout'

class MemoryStorage implements StorageLike {
  readonly data = new Map<string, string>()
  throwOnSet = false

  getItem(key: string): string | null {
    return this.data.get(key) ?? null
  }

  setItem(key: string, value: string): void {
    if (this.throwOnSet) {
      throw new Error('quota')
    }
    this.data.set(key, value)
  }

  removeItem(key: string): void {
    this.data.delete(key)
  }
}

describe('dockLayout', () => {
  it('round-trips a layout with schema version', () => {
    const storage = new MemoryStorage()
    saveDockLayout({ grid: { id: 'root' } }, storage)
    const raw = storage.getItem(LAYOUT_STORAGE_KEY)
    expect(raw).not.toBeNull()
    expect(JSON.parse(raw as string).version).toBe(LAYOUT_SCHEMA_VERSION)
    expect(loadDockLayout(storage)).toEqual({ grid: { id: 'root' } })
  })

  it('returns null and clears corrupt or version-mismatched data', () => {
    const corrupt = new MemoryStorage()
    corrupt.setItem(LAYOUT_STORAGE_KEY, '{not json')
    expect(loadDockLayout(corrupt)).toBeNull()
    expect(corrupt.getItem(LAYOUT_STORAGE_KEY)).toBeNull()

    const wrongVersion = new MemoryStorage()
    wrongVersion.setItem(
      LAYOUT_STORAGE_KEY,
      JSON.stringify({ version: 99, layout: { grid: {} } }),
    )
    expect(loadDockLayout(wrongVersion)).toBeNull()
    expect(wrongVersion.getItem(LAYOUT_STORAGE_KEY)).toBeNull()

    const wrongShape = new MemoryStorage()
    wrongShape.setItem(LAYOUT_STORAGE_KEY, JSON.stringify({ version: 1 }))
    expect(loadDockLayout(wrongShape)).toBeNull()
    expect(wrongShape.getItem(LAYOUT_STORAGE_KEY)).toBeNull()
  })

  it('returns null when nothing is stored', () => {
    expect(loadDockLayout(new MemoryStorage())).toBeNull()
  })

  it('clears stored layout and tolerates storage failures', () => {
    const storage = new MemoryStorage()
    saveDockLayout({ a: 1 }, storage)
    clearDockLayout(storage)
    expect(storage.getItem(LAYOUT_STORAGE_KEY)).toBeNull()

    const failing = new MemoryStorage()
    failing.throwOnSet = true
    expect(() => saveDockLayout({ a: 1 }, failing)).not.toThrow()
  })
})
