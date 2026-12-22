import { describe, expect, it } from 'vitest'

import {
  formatIstDateTime,
  formatIstTime,
  isoToUnixSeconds,
  istCrosshairTimeFormatter,
  istTickMarkFormatter,
} from './time'

describe('time', () => {
  it('converts ISO UTC to Unix seconds', () => {
    expect(isoToUnixSeconds('2026-12-22T03:45:00Z')).toBe(
      Date.UTC(2026, 11, 22, 3, 45, 0) / 1000,
    )
    expect(isoToUnixSeconds('2026-12-22T03:45:00+00:00')).toBe(
      Date.UTC(2026, 11, 22, 3, 45, 0) / 1000,
    )
    expect(() => isoToUnixSeconds('nope')).toThrow()
  })

  it('renders chart times in Asia/Kolkata instead of UTC', () => {
    const unix = isoToUnixSeconds('2026-12-22T03:45:00Z')
    expect(formatIstTime(unix)).toBe('09:15')
    expect(istTickMarkFormatter(unix)).toBe('09:15')
    const crosshair = istCrosshairTimeFormatter(unix)
    expect(crosshair).toContain('09:15')
    expect(crosshair).toContain('22 Dec 2026')
    expect(crosshair).toContain('IST')
  })

  it('formats ISO timestamps in IST and handles invalid input', () => {
    expect(formatIstDateTime('2026-12-22T03:45:00Z')).toContain('09:15')
    expect(formatIstDateTime('invalid')).toBe('—')
    expect(istTickMarkFormatter('not-a-number')).toBe('')
    expect(istCrosshairTimeFormatter(null)).toBe('')
  })
})
