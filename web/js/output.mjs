// Output stage. Stems feed two buses: 'song' (everything except the lead) and 'guide' (the lead
// vocal, see isGuideStem in mix.js). Each bus can have its own reverb and echo (so a lead's reverb
// stays with the lead), built only once a mix uses them. The buses then go out either:
//   stereo: summed into one stereo mix (as before), or
//   split:  song on output channels 1-2, guide folded to mono on channel 3, so a mixer
//           (e.g. XR18 over USB) sets the balance with its faders.
// Works with any BaseAudioContext, so it can be tested with an OfflineAudioContext.

export const SPLIT_CHANNELS = 3;

function impulse(ctx, seconds = 2.6, decay = 3.2) {
  const n = Math.floor(ctx.sampleRate * seconds);
  const buf = ctx.createBuffer(2, n, ctx.sampleRate);
  for (let c = 0; c < 2; c++) {
    const d = buf.getChannelData(c);
    for (let i = 0; i < n; i++) d[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / n, decay);
  }
  return buf;
}

/** A bus: `sum` takes the dry stems. Its effects come from busEffects(). */
export function makeBus(ctx) {
  return { sum: ctx.createGain(), fx: null };
}

/** The bus's reverb and echo, built on first use: `reverbIn` / `echoIn` take the effect sends
 *  and return into `sum`. Until then no convolver or delay exists to process anything. */
export function busEffects(ctx, bus) {
  if (bus.fx) return bus.fx;
  const { sum } = bus;
  const reverbIn = ctx.createGain();
  const conv = ctx.createConvolver();
  conv.buffer = impulse(ctx);
  const revOut = ctx.createGain();
  revOut.gain.value = 0.55;
  reverbIn.connect(conv).connect(revOut).connect(sum);

  const echoIn = ctx.createGain();
  const delay = ctx.createDelay(2);
  delay.delayTime.value = 0.34;
  const fb = ctx.createGain();
  fb.gain.value = 0.32;
  const tone = ctx.createBiquadFilter();
  tone.type = 'lowpass';
  tone.frequency.value = 3800;
  echoIn.connect(delay).connect(tone).connect(fb).connect(delay);
  tone.connect(sum);

  bus.fx = { reverbIn, echoIn };
  return bus.fx;
}

export function canSplit(ctx) {
  return (ctx.destination.maxChannelCount || 2) >= SPLIT_CHANNELS;
}

function limiter(ctx) {
  const l = ctx.createDynamicsCompressor();
  l.threshold.value = -4;
  l.knee.value = 4;
  l.ratio.value = 12;
  l.attack.value = 0.003;
  l.release.value = 0.2;
  return l;
}

/**
 * Connect buses {song, guide} to the destination. mode 'split' falls back to 'stereo' when the
 * output has fewer than 3 channels. Returns {mode, paths: [{master, fade}], disconnect()}:
 * `master` is the mix's master level, `fade` the fade-out gain (kept apart so a mix update
 * can't undo a fade).
 */
export function wireOutput(ctx, buses, want = 'stereo') {
  const mode = want === 'split' && canSplit(ctx) ? 'split' : 'stereo';
  const dest = ctx.destination;
  const nodes = [];
  const path = () => {
    const master = ctx.createGain(), fade = ctx.createGain(), lim = limiter(ctx);
    master.connect(fade).connect(lim);
    nodes.push(master, fade, lim);
    return { master, fade, lim };
  };
  let paths;
  if (mode === 'stereo') {
    const p = path();
    buses.song.sum.connect(p.master);
    buses.guide.sum.connect(p.master);
    dest.channelCount = 2;
    dest.channelCountMode = 'explicit';
    dest.channelInterpretation = 'speakers';
    p.lim.connect(dest);
    paths = [p];
  } else {
    const song = path(), guide = path();
    buses.song.sum.connect(song.master);
    buses.guide.sum.connect(guide.master);
    const lr = ctx.createChannelSplitter(2);
    // Each merger input is one channel: the guide's stereo is folded to mono, 0.5 × (L + R).
    const merge = ctx.createChannelMerger(SPLIT_CHANNELS);
    song.lim.connect(lr);
    lr.connect(merge, 0, 0);
    lr.connect(merge, 1, 1);
    guide.lim.connect(merge, 0, 2);
    nodes.push(lr, merge);
    dest.channelCount = SPLIT_CHANNELS;
    dest.channelCountMode = 'explicit';
    dest.channelInterpretation = 'discrete';
    merge.connect(dest);
    paths = [song, guide];
  }
  return {
    mode,
    paths: paths.map(({ master, fade }) => ({ master, fade })),
    disconnect() {
      buses.song.sum.disconnect();
      buses.guide.sum.disconnect();
      nodes.forEach((n) => n.disconnect());
    },
  };
}
