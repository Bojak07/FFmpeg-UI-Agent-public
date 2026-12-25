// Master-ljudgraf för monitering — en delad AudioContext som alla spårs
// WaveSurfer-mediaelement kopplas in i: källa → masterGain → analysator →
// destination. Master-volym/mute påverkar BARA vad du hör i webbläsaren
// (monitering), inte export/render — värdet sparas i localStorage av
// MasterMeterWidget i TransportBar. Analysatorn avmixar stereo till mono
// (en mätarrad). Elementets egen volym (mute/solo/spårvolym) gäller före
// avtagningen, så mätaren visar den faktiska uppspelningsnivån.

let ctx: AudioContext | null = null;
let masterGain: GainNode | null = null;
let analyser: AnalyserNode | null = null;
let buf: Uint8Array<ArrayBuffer> | null = null;
let volume = 1;
let muted = false;
const connected = new WeakSet<HTMLMediaElement>();

function applyGain(): void {
  if (masterGain) masterGain.gain.value = muted ? 0 : volume;
}

/**
 * Skapa grafen vid första spelningen (då har användaren klickat — context kan
 * då resume:as; skapas den tidigare tystnar ljudet) och koppla in elementet.
 * Returnerar källnoden — AudioHost kopplar ifrån den vid unmount — eller null
 * om elementet redan är inkopplat.
 */
export function ensureTrackConnected(media: HTMLMediaElement): MediaElementAudioSourceNode | null {
  if (connected.has(media)) return null;
  if (!ctx || !masterGain) {
    ctx = new AudioContext();
    masterGain = ctx.createGain();
    analyser = ctx.createAnalyser();
    analyser.fftSize = 1024;
    analyser.smoothingTimeConstant = 0.4;
    masterGain.connect(analyser);
    analyser.connect(ctx.destination);
    buf = new Uint8Array(analyser.fftSize);
    applyGain();
  }
  if (ctx.state === 'suspended') void ctx.resume();
  const source = ctx.createMediaElementSource(media);
  source.connect(masterGain);
  connected.add(media);
  return source;
}

export function setMasterVolume(v: number): void {
  volume = Math.max(0, Math.min(1, v));
  applyGain();
}

export function setMasterMuted(m: boolean): void {
  muted = m;
  applyGain();
}

// Smoothing för mätarvärdet (snabbt anfall, mjukt fall) — delas av widgetens rAF-loop
let smoothed = 0;
let smoothedDb = -Infinity;

/** Master-nivå 0–1 + dB (slätad) — null innan grafen finns (ingen uppspelning än). */
export function readMasterLevel(): { level: number; db: number } | null {
  if (!ctx || !analyser || !buf || ctx.state !== 'running') return null;
  analyser.getByteTimeDomainData(buf);
  let sum = 0;
  for (let i = 0; i < buf.length; i++) {
    const v = (buf[i] - 128) / 128;
    sum += v * v;
  }
  const rms = Math.sqrt(sum / buf.length);
  const db = 20 * Math.log10(rms + 1e-6);
  const level = Math.max(0, Math.min(1, (db + 50) / 50)); // -50 dB → 0, 0 dBFS → 1
  // Snabbt anfall (följ raw direkt när den är högre), mjukt fall mot raw.
  // Fallet måste röra sig MOT raw — att multiplicera ett negativt dB-värde
  // med t.ex. 0.85 driver det mot noll (uppåt) och fastnar vid "-0.0 dB".
  smoothed = level >= smoothed ? level : smoothed * 0.9 + level * 0.1;
  smoothedDb = db >= smoothedDb ? db : smoothedDb * 0.9 + db * 0.1;
  return { level, db: smoothedDb };
}