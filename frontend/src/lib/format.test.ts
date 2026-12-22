import { describe, expect, it } from 'vitest'

import {
  MISSING,
  formatCompactInr,
  formatInr,
  formatPct,
  formatSigned,
  formatVolume,
  toNumber,
} from './format'

describe('format', () => {
  it('formats INR with Indian digit grouping and two decimals', () => {
    expect(formatInr(1234567.891)).toBe('12,34,567.89')
    expect(formatInr('100.5')).toBe('100.50')
    expect(formatInr(0)).toBe('0.00')
  })

  it('renders missing values as an em dash', () => {
    expect(formatInr(null)).toBe(MISSING)
    expect(formatInr(undefined)).toBe(MISSING)
    expect(formatInr('not-a-number')).toBe(MISSING)
    expect(formatSigned(null)).toBe(MISSING)
    expect(formatPct(null)).toBe(MISSING)
    expect(formatVolume(null)).toBe(MISSING)
    expect(formatCompactInr(null)).toBe(MISSING)
  })

  it('formats signed changes and percentages', () => {
    expect(formatSigned(12.5)).toBe('+12.50')
    expect(formatSigned(-3)).toBe('-3.00')
    expect(formatSigned(0)).toBe('0.00')
    expect(formatPct(1.234)).toBe('+1.23%')
    expect(formatPct(-0.5)).toBe('-0.50%')
    expect(formatPct(0)).toBe('0.00%')
  })

  it('formats Cr and L units', () => {
    expect(formatCompactInr(250000000)).toBe('₹25.00 Cr')
    expect(formatCompactInr(150000)).toBe('₹1.50 L')
    expect(formatCompactInr(-150000)).toBe('-₹1.50 L')
    expect(formatCompactInr(5000)).toBe('₹5,000.00')
  })

  it('formats volumes with Indian grouping', () => {
    expect(formatVolume(1234567)).toBe('12,34,567')
  })

  it('converts numeric strings and rejects invalid values', () => {
    expect(toNumber('12.5')).toBe(12.5)
    expect(toNumber(7)).toBe(7)
    expect(toNumber(null)).toBeNull()
    expect(toNumber('')).toBeNull()
    expect(toNumber(Number.NaN)).toBeNull()
  })
})
