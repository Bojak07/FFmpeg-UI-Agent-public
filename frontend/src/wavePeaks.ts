// Klientside-avkodning av klippets källfil för vågformen inuti klippblocket.
// En delad AudioContext + promise-cache per URL — samma fil avkodas bara en
// gång per sidladdning, oberoende av hur många klipp som pekar på den.

let ctx: AudioContext | null = null;
const cache = new Map<string, Promise<AudioBuffer | null>>();

export function getSourceBuffer(url: string): Promise<AudioBuffer | null> {
  let p = cache.get(url);
  if (!p) {
    p = fetch(url)
      .then((r) => (r.ok ? r.arrayBuffer() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((ab) => {
        if (!ctx) ctx = new AudioContext();
        return ctx.decodeAudioData(ab);
      })
      .catch(() => null);
    cache.set(url, p);
  }
  return p;
}

/** Källfilens längd (s) — samma cache som vågformarna, för klampning vid trim. */
export function getSourceDuration(url: string): Promise<number> {
  return getSourceBuffer(url).then((b) => (b ? b.duration : 0));
}

/** Ritar en stapel-vågform över buffertens [from, to] (sekunder) på canvasen.
 *  gainDb skalar amplituden lineärt (10^(dB/20)) så att t.ex. -20 dB ritas
 *  vid 10 % höjd — vågformarna speglar klippets faktiska gain. */
export function drawPeaks(
  canvas: HTMLCanvasElement,
  buffer: AudioBuffer,
  from: number,
  to: number,
  color: string,
  gainDb = 0,
) {
  const dpr = window.devicePixelRatio || 1;
  const cssW = canvas.clientWidth || 1;
  const cssH = canvas.clientHeight || 1;
  canvas.width = Math.max(1, Math.floor(cssW * dpr));
  canvas.height = Math.max(1, Math.floor(cssH * dpr));
  const c = canvas.getContext('2d');
  if (!c) return;
  c.clearRect(0, 0, canvas.width, canvas.height);
  const sr = buffer.sampleRate;
  const data = buffer.getChannelData(0);
  const a = Math.max(0, Math.min(data.length - 1, Math.floor(from * sr)));
  const b = Math.max(a + 1, Math.min(data.length, Math.ceil(to * sr)));
  const cols = Math.max(1, Math.min(Math.floor(cssW), 600));
  const colW = canvas.width / cols;
  const mid = canvas.height / 2;
  const amp = (canvas.height / 2 - 1) * Math.pow(10, gainDb / 20);
  const span = b - a;
  c.fillStyle = color;
  for (let x = 0; x < cols; x++) {
    const s0 = a + Math.floor((span * x) / cols);
    const s1 = a + Math.floor((span * (x + 1)) / cols);
    let min = 0;
    let max = 0;
    // Begränsa skanningen så att långa regioner förblir billiga att rita
    const step = Math.max(1, Math.floor((s1 - s0) / 2000));
    for (let i = s0; i < s1; i += step) {
      const v = data[i];
      if (v < min) min = v;
      if (v > max) max = v;
    }
    const y0 = mid - max * amp;
    const y1 = mid - min * amp;
    c.fillRect(Math.floor(x * colW), y0, Math.ceil(colW), Math.max(1, y1 - y0));
  }
}