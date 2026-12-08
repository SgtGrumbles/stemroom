import test from 'node:test';
import assert from 'node:assert/strict';
import { livePosition, reportAge, createDisplayClock } from '../web/js/clock.mjs';

test('livePosition extrapolates from receivedAt on this clock, ignoring the server time "at"', () => {
  const stage = { status: 'playing', position: 10, rate: 1, at: 1e12, receivedAt: 100 };
  assert.equal(livePosition(stage, 102.5), 12.5);
  assert.equal(livePosition({ ...stage, rate: 0.5 }, 102), 11);
  assert.equal(livePosition({ ...stage, status: 'paused' }, 200), 10);
  assert.equal(reportAge(stage, 103), 3);
  assert.equal(reportAge({ status: 'idle' }, 103), Infinity);
});

test('display clock applies the offset and ignores small report jitter', () => {
  const clock = createDisplayClock(0.08);
  clock.update({ status: 'playing', position: 10, rate: 1, receivedAt: 100 }, 100);
  assert.equal(clock.time(0, 101), 11);
  assert.equal(clock.time(250, 101), 11.25);
  assert.equal(clock.time(-500, 101), 10.5);
  // 50 ms off: keep the smooth anchor.
  clock.update({ status: 'playing', position: 11.05, rate: 1, receivedAt: 101 }, 101);
  assert.equal(clock.time(0, 102), 12);
  // 300 ms off: jump to the report.
  clock.update({ status: 'playing', position: 12.3, rate: 1, receivedAt: 102 }, 102);
  assert.ok(Math.abs(clock.time(0, 102) - 12.3) < 1e-9);
  // Pause freezes it.
  clock.update({ status: 'paused', position: 12.4, rate: 1, receivedAt: 102.1 }, 102.1);
  assert.ok(Math.abs(clock.time(0, 110) - 12.4) < 1e-9);
});
