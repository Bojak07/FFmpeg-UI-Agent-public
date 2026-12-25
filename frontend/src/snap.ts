// Ren snap/logik för tidslinjen: BPM-gridintervall + snap-beräkning vid drag.
// Extraherad ur Timeline.tsx så att beräkningarna går att enhetstesta utan React/DOM.

import type { GridDivision } from './types';

/** Max snap-avstånd i skärmpx */
export const SNAP_THRESHOLD_PX = 12;
/** Minsta avstånd (px) mellan grid-linjer innan Auto väljer grövre indelning */
export const MIN_GRID_SPACING_PX = 7;
export const DIVISION_FACTOR: Record<Exclude<GridDivision, 'auto'>, number> = { 4: 1, 8: 2, 16: 4 };

/** Klipp som deltar i snapning (drag-klippet exkluderas via excludeId) */
export interface SnapClip {
  id: string;
  start: number;
  duration: number;
}

/** Minsta spårstruktur snapTime behöver: klippen på varje spår */
export interface SnapTrack {
  clips: readonly SnapClip[];
}

/** BPM-gridets intervall (s) — null utan giltigt BPM.
 *  Autoläget grupperar slagen till 2 resp. 4 takter när avståndet blir < MIN_GRID_SPACING_PX. */
export function bpmGridInterval(bpm: number | null, division: GridDivision, pxPerSec: number): number | null {
  if (!bpm || bpm <= 0) return null;
  const beat = 60 / bpm;
  let factor = 1;
  if (division === 'auto') {
    for (const f of [4, 2, 1]) {
      if ((beat / f) * pxPerSec >= MIN_GRID_SPACING_PX) {
        factor = f;
        break;
      }
    }
  } else {
    factor = DIVISION_FACTOR[division];
  }
  return beat / factor;
}

/** Närmaste snap-kandidat (BPM-grid + andra klipps kanter + 0) till tid `t`,
 *  avståndet mätt i skärmpx; utanför tröskeln eller snap av = `t` i praktiken.
 *  Resultatet klampas aldrig under 0. */
export function computeSnapTime(
  t: number,
  tracks: readonly SnapTrack[],
  excludeId: string,
  opts: { enabled: boolean; pxPerSec: number; bpm: number | null; division: GridDivision },
): number {
  if (!opts.enabled) return t;
  const px = opts.pxPerSec > 0 ? opts.pxPerSec : 1;
  const pxThreshold = SNAP_THRESHOLD_PX / px;
  let best = t;
  let bestDist = Infinity;
  const consider = (cand: number, threshold: number) => {
    const d = Math.abs(t - cand);
    if (d <= threshold && d < bestDist) {
      bestDist = d;
      best = cand;
    }
  };
  consider(0, pxThreshold);
  for (const tr of tracks) {
    for (const c of tr.clips) {
      if (c.id === excludeId) continue;
      consider(c.start, pxThreshold);
      consider(c.start + c.duration, pxThreshold);
    }
  }
  const interval = bpmGridInterval(opts.bpm, opts.division, opts.pxPerSec);
  if (interval) {
    consider(Math.round(t / interval) * interval, Math.min(interval * 0.35, pxThreshold));
  }
  return Math.max(0, best);
}