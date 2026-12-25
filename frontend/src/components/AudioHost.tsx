import { useEffect, useRef } from 'react';
import WaveSurfer from 'wavesurfer.js';
import { ensureTrackConnected } from '../audioMeter';

interface AudioHostProps {
  audioUrl: string | null;
  duration: number;
  volume: number;
  playbackRate: number;
  onInstance: (ws: WaveSurfer | null) => void;
  onTime: (t: number) => void;
  onPlayState: (playing: boolean) => void;
  /** Ljudmotorn har laddats (eller misslyckats/avbröts) — transporten hoppar
   *  över spår utan laddad media så att play()/playhead inte desynkas */
  onLoadState?: (loaded: boolean) => void;
}

/**
 * Dold WaveSurfer-instance per spår — ljudmotorn bakom DAW-vyn. Den gamla
 * vågforms-UI:t är borta; uppspelning, synk och tidseventen kommer fortfarande
 * från WaveSurfer, medan klipp och vågform ritas av Timeline/ClipBlock.
 */
export function AudioHost({
  audioUrl,
  duration,
  volume,
  playbackRate,
  onInstance,
  onTime,
  onPlayState,
  onLoadState,
}: AudioHostProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const wsRef = useRef<WaveSurfer | null>(null);
  const cbRef = useRef({ onInstance, onTime, onPlayState, onLoadState });
  useEffect(() => {
    cbRef.current = { onInstance, onTime, onPlayState, onLoadState };
  });

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const ws = WaveSurfer.create({
      container,
      height: 4,
      barWidth: 1,
      barGap: 0,
      fillParent: false,
      minPxPerSec: 1,
      interact: false,
    });
    wsRef.current = ws;
    ws.on('timeupdate', (t: number) => cbRef.current.onTime(t));
    ws.on('audioprocess', (t: number) => cbRef.current.onTime(t));
    // Koppla in ljudmotorn i master-grafen vid första spelningen (då har
    // användaren klickat — AudioContext kan då starta). Källnoden kopplas
    // ifrån vid unmount.
    let sourceNode: MediaElementAudioSourceNode | null = null;
    ws.on('play', () => {
      cbRef.current.onPlayState(true);
      if (!sourceNode) {
        const media = ws.getMediaElement();
        if (media) sourceNode = ensureTrackConnected(media);
      }
    });
    ws.on('pause', () => cbRef.current.onPlayState(false));
    ws.on('finish', () => cbRef.current.onPlayState(false));
    cbRef.current.onInstance(ws);
    return () => {
      cbRef.current.onInstance(null);
      sourceNode?.disconnect();
      ws.destroy();
      wsRef.current = null;
    };
  }, []);

  // Ladda om ljud när url/längd ändras (backendns ?v= räcker som cache-bust)
  useEffect(() => {
    const ws = wsRef.current;
    if (!ws) return;
    if (!audioUrl) {
      // Spåret har ingen mix ännu (t.ex. trasig render) — meddela transporten
      cbRef.current.onLoadState?.(false);
      return;
    }
    let alive = true;
    ws.load(audioUrl)
      .then(() => {
        if (alive) cbRef.current.onLoadState?.(true);
      })
      .catch(() => {
        // Filen kan saknas ännu (t.ex. strax efter import) — ignorera ljudsidan,
        // men rapportera att motorn inte är klar så transporten hoppar över den
        if (alive) cbRef.current.onLoadState?.(false);
      });
    return () => {
      alive = false;
    };
  }, [audioUrl, duration]);

  useEffect(() => {
    wsRef.current?.setVolume(volume);
  }, [volume]);

  useEffect(() => {
    wsRef.current?.setPlaybackRate(playbackRate, true);
  }, [playbackRate]);

  return (
    <div
      ref={containerRef}
      className="absolute w-1 h-1 overflow-hidden opacity-0 pointer-events-none"
      aria-hidden
    />
  );
}