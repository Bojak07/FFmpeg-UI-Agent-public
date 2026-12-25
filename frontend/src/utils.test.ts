// Enhetstester för formatTime — formaten är m:ss där minuterna inte
// wrapas kring 60 (timmar förekommer inte).
import { describe, it, expect } from 'vitest';
import { formatTime } from './utils';

describe('formatTime', () => {
  it('formaterar sekunder som m:ss med tvåsiffriga sekunder', () => {
    expect(formatTime(0)).toBe('0:00');
    expect(formatTime(5)).toBe('0:05');
    expect(formatTime(65)).toBe('1:05');
    expect(formatTime(3599)).toBe('59:59');
  });

  it('minuter växer förbi 60 (ingen timmes-wrap)', () => {
    expect(formatTime(3661)).toBe('61:01');
    expect(formatTime(36000)).toBe('600:00');
  });

  it('bråkdelssekunder trunkeras nedåt', () => {
    expect(formatTime(5.7)).toBe('0:05');
    expect(formatTime(59.999)).toBe('0:59');
  });

  it('negativa värden ger udda formatering — dokumenterar nuvarande beteende', () => {
    // Math.floor på negativa ger negativ minut och negativa sekunder;
    // padStart gör ingenting eftersom "-5" redan är två tecken.
    expect(formatTime(-5)).toBe('-1:-5');
  });

  it('NaN ger "NaN:NaN"', () => {
    expect(formatTime(Number.NaN)).toBe('NaN:NaN');
  });
});