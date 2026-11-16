import assert from 'node:assert/strict'
import { test } from 'node:test'
import { dateTimeInstant, expiredActivityRange, hongKongDateTime } from '../src/date-time.ts'

test('minute filters use Hong Kong time independently of the machine timezone', () => {
  const original = process.env.TZ
  try {
    for (const tz of ['UTC', 'America/Los_Angeles', 'Asia/Hong_Kong']) {
      process.env.TZ = tz
      assert.equal(hongKongDateTime(new Date('2026-11-15T16:37:59Z')), '2026-11-16T00:37')
      assert.equal(dateTimeInstant('2026-11-16T00:37'), '2026-11-15T16:37:00.000Z')
    }
  } finally { if (original === undefined) delete process.env.TZ; else process.env.TZ = original }
})
test('expired activity defaults span 72 hours across year and leap day boundaries', () => {
  for (const [now,start,end] of [
    ['2026-01-01T00:15:45Z','2025-12-29T08:15','2026-01-01T08:15'],
    ['2024-03-01T00:30:00Z','2024-02-27T08:30','2024-03-01T08:30'],
  ]) {
    const range = expiredActivityRange(new Date(now))
    assert.deepEqual(range, {start,end})
    assert.equal(Date.parse(dateTimeInstant(end)) - Date.parse(dateTimeInstant(start)), 72 * 3600000)
  }
})
test('invalid calendar dates and out of range times are rejected', () => {
  for (const value of ['', '2026-02-30T10:00', '2026-11-16T24:00', '2026-11-16T10:60']) assert.throws(() => dateTimeInstant(value))
  assert.equal(dateTimeInstant('2024-02-29T23:59'), '2024-02-29T15:59:00.000Z')
})
