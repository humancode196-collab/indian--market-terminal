export const MISSING = '—'

export type Numeric = number | string | null | undefined

const inrFull = new Intl.NumberFormat('en-IN', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
})

const inrCompact = new Intl.NumberFormat('en-IN', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
})

const volumeFormat = new Intl.NumberFormat('en-IN', {
  maximumFractionDigits: 0,
})

export function toNumber(value: Numeric): number | null {
  if (value === null || value === undefined) {
    return null
  }
  if (typeof value === 'string' && value.trim() === '') {
    return null
  }
  const parsed = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

export function formatInr(value: Numeric): string {
  const n = toNumber(value)
  if (n === null) {
    return MISSING
  }
  return inrFull.format(n)
}

export function formatSigned(value: Numeric): string {
  const n = toNumber(value)
  if (n === null) {
    return MISSING
  }
  return `${n > 0 ? '+' : ''}${inrFull.format(n)}`
}

export function formatPct(value: Numeric): string {
  const n = toNumber(value)
  if (n === null) {
    return MISSING
  }
  return `${n > 0 ? '+' : ''}${n.toFixed(2)}%`
}

export function formatCompactInr(value: Numeric): string {
  const n = toNumber(value)
  if (n === null) {
    return MISSING
  }
  const abs = Math.abs(n)
  const sign = n < 0 ? '-' : ''
  if (abs >= 1e7) {
    return `${sign}₹${inrCompact.format(abs / 1e7)} Cr`
  }
  if (abs >= 1e5) {
    return `${sign}₹${inrCompact.format(abs / 1e5)} L`
  }
  return `${sign}₹${inrFull.format(abs)}`
}

export function formatVolume(value: Numeric): string {
  const n = toNumber(value)
  if (n === null) {
    return MISSING
  }
  return volumeFormat.format(n)
}
