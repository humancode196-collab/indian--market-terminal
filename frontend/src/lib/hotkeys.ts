const EDITABLE_TAGS = new Set(['INPUT', 'TEXTAREA', 'SELECT'])

interface EditableCandidate {
  tagName?: unknown
  isContentEditable?: unknown
}

export function isEditableTarget(target: EventTarget | null): boolean {
  if (target === null) {
    return false
  }
  const candidate = target as EditableCandidate
  if (
    typeof candidate.tagName === 'string' &&
    EDITABLE_TAGS.has(candidate.tagName.toUpperCase())
  ) {
    return true
  }
  return candidate.isContentEditable === true
}

export function isGoFocusShortcut(event: KeyboardEvent): boolean {
  if (event.key !== '/' || event.defaultPrevented) {
    return false
  }
  if (event.ctrlKey || event.metaKey || event.altKey) {
    return false
  }
  return !isEditableTarget(event.target)
}

export function isEscapeKey(event: KeyboardEvent): boolean {
  return event.key === 'Escape'
}
