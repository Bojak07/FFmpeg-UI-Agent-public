import { describe, expect, it } from 'vitest';
import { describeOperation } from './libraryEffects';

describe('describeOperation', () => {
  it('visar förval när parametrar saknas', () => {
    expect(describeOperation({ action: 'normalize' })).toBe(
      'Normalisera (I -16 LUFS, TP -1,5 dB, LRA 11)',
    );
    expect(describeOperation({ action: 'volume' })).toBe('Volym 0 dB');
    expect(describeOperation({ action: 'echo' })).toBe(
      'Eko (250 ms, in 0,8, ut 0,9, decay 0,3)',
    );
  });

  it('beskriver konfigurerade parametrar', () => {
    expect(describeOperation({
      action: 'volume', gain_db: -6,
    })).toBe('Volym -6 dB');
    expect(describeOperation({
      action: 'normalize', loudness_i: -23, true_peak_db: -1, loudness_range: 7,
    })).toBe('Normalisera (I -23 LUFS, TP -1 dB, LRA 7)');
    expect(describeOperation({
      action: 'modulation', modulation_type: 'flanger',
      modulation_rate: 1.2, modulation_depth: 4,
    })).toBe('Flanger (1,2 Hz, styrka 4)');
    expect(describeOperation({
      action: 'channel', channel_mode: 'extract', channel_index: 1,
    })).toBe('Kanaler: extrahera kanal 1');
    expect(describeOperation({
      action: 'distortion', crush_bits: 4, sample_rate: 8000,
    })).toBe('Bitcrusher (4 bitar, 8000 Hz)');
    expect(describeOperation({
      action: 'fade', fade_type: 'out', duration_sec: 2,
    })).toBe('Fade out 2 s');
  });

  it('hanterar parametefria effekter', () => {
    expect(describeOperation({ action: 'reverse' })).toBe('Baklänges');
    expect(describeOperation({ action: 'pitch', pitch_semitones: 2 })).toBe(
      'Tonhöjd 2 halva toner',
    );
  });
});
