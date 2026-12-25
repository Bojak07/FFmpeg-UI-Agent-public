// Enhetstester för ren snap/logik (bpmGridInterval + computeSnapTime, extraherad
// ur Timeline.tsx). Standardscenario: pxPerSec = 100 ger snaptröskel 12/100 = 0,12 s.
import { describe, it, expect } from 'vitest';
import { bpmGridInterval, computeSnapTime, type SnapClip, type SnapTrack } from './snap';

const BASE = { enabled: true, pxPerSec: 100, bpm: null, division: 'auto' as const };

function clip(id: string, start: number, duration = 0): SnapClip {
  return { id, start, duration };
}
function track(...clips: SnapClip[]): SnapTrack {
  return { clips };
}

describe('computeSnapTime', () => {
  it('snap av → tiden lämnas orörd även nära kandidater', () => {
    const t = computeSnapTime(1.05, [track(clip('a', 1))], 'drag', { ...BASE, enabled: false });
    expect(t).toBe(1.05);
  });

  it('kandidat inom tröskeln snapas till', () => {
    const t = computeSnapTime(1.1, [track(clip('a', 1))], 'drag', BASE);
    expect(t).toBe(1);
  });

  it('kandidat utanför tröskeln lämnas orörd', () => {
    const t = computeSnapTime(1.5, [track(clip('a', 1))], 'drag', BASE);
    expect(t).toBe(1.5);
  });

  it('närmaste kandidat vinner (klippets start och slut räknas som kanter)', () => {
    // pxPerSec=10 → tröskel 1.2 s så båda kanterna är kandidater från t=1.4.
    // a: kanter 1.0 och 2.0; b: kant 2.0.
    const tracks = [track(clip('a', 1, 1), clip('b', 2))];
    const WIDE = { ...BASE, pxPerSec: 10 };
    // t=1.9 är närmast 2.0
    expect(computeSnapTime(1.9, tracks, 'drag', WIDE)).toBe(2);
    // t=1.4: 1.0 (d=0.4) slår 2.0 (d=0.6)
    expect(computeSnapTime(1.4, tracks, 'drag', WIDE)).toBe(1);
  });

  it('lika avstånd → den först ansedda kandidaten vinner', () => {
    // pxPerSec=10 ger tröskel 1.2 s; t=1.5 ligger exakt mitt emellan 1.0 och 2.0.
    const tracks = [track(clip('a', 1), clip('b', 2))];
    const t = computeSnapTime(1.5, tracks, 'drag', { ...BASE, pxPerSec: 10 });
    expect(t).toBe(1);
  });

  it('0 är alltid en kandidat', () => {
    // t=0.05 är inom 0.12 från 0 → snapas till 0.
    expect(computeSnapTime(0.05, [], 'drag', BASE)).toBe(0);
    // Men ett klipp närmare noll vinner i stället.
    expect(computeSnapTime(0.09, [track(clip('a', 0.1))], 'drag', BASE)).toBe(0.1);
  });

  it('resultatet klampas aldrig under 0', () => {
    expect(computeSnapTime(-0.05, [], 'drag', BASE)).toBe(0);
  });

  it('excludeId exkluderas — drag-klippets egna kanter snapas inte mot', () => {
    const tracks = [track(clip('drag', 1), clip('b', 1.1))];
    // t=1.03: egna kanten 1.0 (d=0.03) exkluderas → 1.1 (d=0.07) vinns
    expect(computeSnapTime(1.03, tracks, 'drag', BASE)).toBe(1.1);
    // Utan exkludering hade 1.0 (d=0.03) vunnit istället.
    expect(computeSnapTime(1.03, tracks, 'annat-id', BASE)).toBe(1);
  });
});

describe('computeSnapTime med BPM-grid', () => {
  const GRID = { enabled: true, pxPerSec: 100, bpm: 120, division: 4 as const };

  it('snapas till närmaste gridpunkt inom min(interval*0.35, pxTröskel)', () => {
    // beat=0.5, interval=0.5, gridtröskel = min(0.175, 0.12) = 0.12
    expect(computeSnapTime(0.52, [], 'drag', GRID)).toBe(0.5);
    expect(computeSnapTime(1.48, [], 'drag', GRID)).toBeCloseTo(1.5);
    // Utanför gridtröskeln → orörd
    expect(computeSnapTime(0.7, [], 'drag', GRID)).toBe(0.7);
  });

  it('gridtröskeln min(0.35*interval, pxTröskel) gör intervallet trängre vid snabbt tempo', () => {
    // bpm=600 → beat 0.1, interval 0.1, gridtröskel = min(0.035, 0.12) = 0.035
    const FAST = { ...GRID, bpm: 600 };
    // t=0.08: gridpunkt 0.1 (d=0.02 ≤ 0.035) slår kandidaten 0 (d=0.08)
    expect(computeSnapTime(0.08, [], 'drag', FAST)).toBeCloseTo(0.1);
    // t=0.06: gridavståndet för stort (d=0.04 > 0.035) → 0 (d=0.06 ≤ pxTröskel) vinner
    expect(computeSnapTime(0.06, [], 'drag', FAST)).toBe(0);
  });

  it('klippkant och gridpunkt tävlar — närmaste vinns', () => {
    const tracks = [track(clip('a', 0.4))];
    // t=0.48: kanten 0.4 (d=0.08) men gridpunkten 0.5 (d=0.02) är närmast
    expect(computeSnapTime(0.48, tracks, 'drag', GRID)).toBeCloseTo(0.5);
    // t=0.42: kanten 0.4 (d=0.02) är närmast gridpunkten 0.5 (d=0.08)
    expect(computeSnapTime(0.42, tracks, 'drag', GRID)).toBeCloseTo(0.4);
  });
});

describe('bpmGridInterval', () => {
  it('null utan giltigt BPM', () => {
    expect(bpmGridInterval(null, 'auto', 100)).toBeNull();
    expect(bpmGridInterval(0, 'auto', 100)).toBeNull();
    expect(bpmGridInterval(-30, 'auto', 100)).toBeNull();
  });

  it('specifika indelningar ger beat/faktor oberoende av pxPerSec', () => {
    // bpm=120 → beat 0.5
    expect(bpmGridInterval(120, 4, 100)).toBe(0.5);
    expect(bpmGridInterval(120, 8, 100)).toBe(0.25);
    expect(bpmGridInterval(120, 16, 100)).toBe(0.125);
    expect(bpmGridInterval(120, 4, 1)).toBe(0.5);
    expect(bpmGridInterval(120, 4, 1000)).toBe(0.5);
  });

  it('auto grupperar slagen när avståndet blir trängre än MIN_GRID_SPACING_PX', () => {
    // bpm=120 → beat 0.5; slagavstånd = 0.125*pxPerSec
    expect(bpmGridInterval(120, 'auto', 200)).toBe(0.125); // 25 px ≥ 7 → faktor 4
    expect(bpmGridInterval(120, 'auto', 56)).toBe(0.125); // exakt 7 px gränsen (>=)
    expect(bpmGridInterval(120, 'auto', 30)).toBe(0.25); // 3.75 < 7, 7.5 ≥ 7 → faktor 2
    expect(bpmGridInterval(120, 'auto', 10)).toBe(0.5); // alla < 7 → faktor 1
    // bpm=60 → beat 1.0: bara faktor 1 ger ≥ 7 px vid pxPerSec=7
    expect(bpmGridInterval(60, 'auto', 7)).toBe(1);
  });
});