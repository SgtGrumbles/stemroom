// Playback clock maths shared by remotes and the TV display. Pure: no DOM, no sockets.
// Every stage report is stamped with receivedAt (this device's performance.now() in seconds, minus the
// report's age), so nothing ever compares the server's clock with this device's clock.

export const nowSec = () => performance.now() / 1000;

/** Seconds since the stage last reported, on this device's clock. */
export function reportAge(stage, now = nowSec()) {
  return stage?.receivedAt == null ? Infinity : now - stage.receivedAt;
}

/** Stage position extrapolated to "now" (the player only reports about once a second). */
export function livePosition(stage, now = nowSec()) {
  if (!stage) return 0;
  const pos = stage.position || 0;
  if (stage.status !== 'playing' || stage.receivedAt == null) return pos;
  return pos + (now - stage.receivedAt) * (stage.rate || 1);
}

/**
 * A smoothed clock for the display. It keeps its own anchor and only re-anchors when a report is more
 * than `tolerance` seconds off (or play state / speed changed), so lyrics don't jitter once a second.
 * offsetMs > 0 shows lyrics earlier, to make up for audio delay on the player's side.
 */
export function createDisplayClock(tolerance = 0.08) {
  let anchor = null;  // {pos, at, rate, playing}
  const estimate = (now) => (anchor.playing ? anchor.pos + (now - anchor.at) * anchor.rate : anchor.pos);
  return {
    update(stage, now = nowSec()) {
      const playing = stage?.status === 'playing';
      const rate = stage?.rate || 1;
      const reported = livePosition(stage, now);
      if (!anchor || anchor.playing !== playing || anchor.rate !== rate || Math.abs(reported - estimate(now)) > tolerance) {
        anchor = { pos: reported, at: now, rate, playing };
      }
    },
    time(offsetMs = 0, now = nowSec()) {
      return (anchor ? estimate(now) : 0) + offsetMs / 1000;
    },
  };
}
