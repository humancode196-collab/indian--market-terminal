import { MISSING } from './format'

const IST_TIME_ZONE = 'Asia/Kolkata'

const istTime = new Intl.DateTimeFormat('en-GB', {
  timeZone: IST_TIME_ZONE,
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

const istDateTime = new Intl.DateTimeFormat('en-GB', {
  timeZone: IST_TIME_ZONE,
  day: '2-digit',
  month: 'short',
  year: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

export function isoToUnixSeconds(iso: string): number {
  const ms = Date.parse(iso)
  if (Number.isNaN(ms)) {
    throw new Error('invalid ISO timestamp')
  }
  return Math.floor(ms / 1000)
}

export function formatIstTime(unixSeconds: number): string {
  return istTime.format(new Date(unixSeconds * 1000))
}

export function formatIstDateTime(value: string | number): string {
  const date =
    typeof value === 'number' ? new Date(value * 1000) : new Date(value)
  if (Number.isNaN(date.getTime())) {
    return MISSING
  }
  return `${istDateTime.format(date)} IST`
}

export function istTickMarkFormatter(time: unknown): string {
  if (typeof time !== 'number') {
    return ''
  }
  return formatIstTime(time)
}

export function istCrosshairTimeFormatter(time: unknown): string {
  if (typeof time !== 'number') {
    return ''
  }
  return formatIstDateTime(time)
}
