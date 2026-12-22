import { describe, expect, it } from 'vitest'

import { isEditableTarget, isEscapeKey, isGoFocusShortcut } from './hotkeys'

function keyEvent(
  overrides: Partial<KeyboardEvent> & { target?: unknown },
): KeyboardEvent {
  return {
    key: '/',
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    defaultPrevented: false,
    target: null,
    ...overrides,
  } as unknown as KeyboardEvent
}

describe('hotkeys', () => {
  it('detects editable targets', () => {
    expect(isEditableTarget(null)).toBe(false)
    expect(
      isEditableTarget({ tagName: 'INPUT' } as unknown as EventTarget),
    ).toBe(true)
    expect(
      isEditableTarget({ tagName: 'textarea' } as unknown as EventTarget),
    ).toBe(true)
    expect(
      isEditableTarget({ tagName: 'SELECT' } as unknown as EventTarget),
    ).toBe(true)
    expect(
      isEditableTarget({
        tagName: 'DIV',
        isContentEditable: true,
      } as unknown as EventTarget),
    ).toBe(true)
    expect(
      isEditableTarget({ tagName: 'DIV' } as unknown as EventTarget),
    ).toBe(false)
  })

  it('allows / focus only outside inputs and without modifiers', () => {
    const div = { tagName: 'DIV' } as unknown as EventTarget
    const input = { tagName: 'INPUT' } as unknown as EventTarget
    expect(isGoFocusShortcut(keyEvent({ target: div }))).toBe(true)
    expect(isGoFocusShortcut(keyEvent({ target: input }))).toBe(false)
    expect(isGoFocusShortcut(keyEvent({ target: div, ctrlKey: true }))).toBe(
      false,
    )
    expect(isGoFocusShortcut(keyEvent({ target: div, metaKey: true }))).toBe(
      false,
    )
    expect(isGoFocusShortcut(keyEvent({ target: div, altKey: true }))).toBe(
      false,
    )
    expect(isGoFocusShortcut(keyEvent({ target: div, key: 'x' }))).toBe(false)
    expect(
      isGoFocusShortcut(keyEvent({ target: div, defaultPrevented: true })),
    ).toBe(false)
  })

  it('detects Escape', () => {
    expect(isEscapeKey(keyEvent({ key: 'Escape' }))).toBe(true)
    expect(isEscapeKey(keyEvent({ key: 'Enter' }))).toBe(false)
  })
})
