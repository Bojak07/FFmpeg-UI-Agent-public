// Enhetstester för wavePeaks avkodningscache. Fetch och AudioContext stubbas
// som globals, och modulen importeras på nytt (vi.resetModules) per test eftersom
// cache-Map och AudioContext är module-level state som annars läcker över testerna.
import { describe, it, expect, vi, afterEach } from 'vitest';

function fakeBuffer(duration: number): AudioBuffer {
  return {
    duration,
    sampleRate: 44100,
    getChannelData: () => new Float32Array(44100),
  } as unknown as AudioBuffer;
}

interface Stubbed {
  fetch: ReturnType<typeof vi.fn>;
  decode: ReturnType<typeof vi.fn>;
  ctxCount: () => number;
}

/** Stubbar globala fetch + AudioContext; returnerar mocks och antal skapade ctx. */
function stubGlobals(opts: { duration?: number; httpOk?: boolean; decodeFails?: boolean } = {}): Stubbed {
  const { duration = 2.5, httpOk = true, decodeFails = false } = opts;
  const fetch = vi.fn(async () =>
    httpOk
      ? { ok: true, arrayBuffer: () => Promise.resolve(new ArrayBuffer(8)) }
      : { ok: false, status: 404 },
  );
  const decode = vi.fn(() =>
    decodeFails ? Promise.reject(new Error('decode')) : Promise.resolve(fakeBuffer(duration)),
  );
  let ctxCount = 0;
  class FakeAudioContext {
    decodeAudioData = decode;
    constructor() {
      ctxCount++;
    }
  }
  vi.stubGlobal('fetch', fetch);
  vi.stubGlobal('AudioContext', FakeAudioContext);
  return { fetch, decode, ctxCount: () => ctxCount };
}

/** Färsk modulinstans — noll cache, noll AudioContext. */
async function loadFresh() {
  vi.resetModules();
  return import('./wavePeaks');
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
});

describe('getSourceBuffer', () => {
  it('samma URL hämtas och avkodas bara en gång (cache)', async () => {
    const g = stubGlobals();
    const { getSourceBuffer } = await loadFresh();
    const [a, b] = await Promise.all([
      getSourceBuffer('/files/a.wav'),
      getSourceBuffer('/files/a.wav'),
    ]);
    expect(g.fetch).toHaveBeenCalledTimes(1);
    expect(g.decode).toHaveBeenCalledTimes(1);
    expect(a).toBe(b); // Samma cachead promise → samma bufferobjekt
  });

  it('två olika URL:er hämtas separat men delar en AudioContext', async () => {
    const g = stubGlobals();
    const { getSourceBuffer } = await loadFresh();
    const [a, b] = await Promise.all([
      getSourceBuffer('/files/a.wav'),
      getSourceBuffer('/files/b.wav'),
    ]);
    expect(g.fetch).toHaveBeenCalledTimes(2);
    expect(g.decode).toHaveBeenCalledTimes(2);
    expect(a).not.toBe(b);
    expect(g.ctxCount()).toBe(1); // Delad AudioContext
  });

  it('HTTP !ok ger null', async () => {
    const g = stubGlobals({ httpOk: false });
    const { getSourceBuffer } = await loadFresh();
    await expect(getSourceBuffer('/files/a.wav')).resolves.toBeNull();
    expect(g.decode).not.toHaveBeenCalled();
  });

  it('avvisande decodeAudioData ger null', async () => {
    stubGlobals({ decodeFails: true });
    const { getSourceBuffer } = await loadFresh();
    await expect(getSourceBuffer('/files/a.wav')).resolves.toBeNull();
  });

  it('cachad null hämtas inte om — andra anropet återanvänder resultatet', async () => {
    const g = stubGlobals({ httpOk: false });
    const { getSourceBuffer } = await loadFresh();
    await expect(getSourceBuffer('/files/a.wav')).resolves.toBeNull();
    await expect(getSourceBuffer('/files/a.wav')).resolves.toBeNull();
    expect(g.fetch).toHaveBeenCalledTimes(1);
  });
});

describe('getSourceDuration', () => {
  it('returnerar den avkodade buffertens längd', async () => {
    stubGlobals({ duration: 3.25 });
    const { getSourceDuration } = await loadFresh();
    await expect(getSourceDuration('/files/a.wav')).resolves.toBe(3.25);
  });

  it('returnerar 0 när bufferten blir null', async () => {
    stubGlobals({ httpOk: false });
    const { getSourceDuration } = await loadFresh();
    await expect(getSourceDuration('/files/a.wav')).resolves.toBe(0);
  });
});