import { useEffect, useRef } from 'react';
import type { ClipState } from '../types';
import { drawPeaks, getSourceBuffer } from '../wavePeaks';

export type DragMode = 'move' | 'trim-start' | 'trim-end';

export interface ClipColor {
  bg: string;
  border: string;
  text: string;
  wave: string;
}

interface ClipBlockProps {
  clip: ClipState;
  /** /files-URL till källfilen — vågformen ritas från den, inte från mixen */
  sourceUrl: string;
  color: ClipColor;
  /** Position och bredd i content-koordinat (px) */
  left: number;
  width: number;
  /** Visad längd (s) — följer trim/drag, för title-attributen */
  duration: number;
  /** Källfilens region (s) som vågformen visar — följer trimen */
  srcFrom: number;
  srcTo: number;
  selected: boolean;
  dragging: boolean;
  offTarget: boolean;
  busy: boolean;
  onPointerDown: (e: React.PointerEvent, mode: DragMode) => void;
  onPointerMove: (e: React.PointerEvent) => void;
  onPointerUp: (e: React.PointerEvent) => void;
  onPointerCancel: () => void;
}

/** Ett klipp som färgat block i spårets rad — BandLab-liknande med vågform inuti. */
export function ClipBlock({
  clip,
  sourceUrl,
  color,
  left,
  width,
  duration,
  srcFrom,
  srcTo,
  selected,
  dragging,
  offTarget,
  busy,
  onPointerDown,
  onPointerMove,
  onPointerUp,
  onPointerCancel,
}: ClipBlockProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const gainLabel =
    clip.gain_db !== null && clip.gain_db !== 0
      ? `${clip.gain_db > 0 ? '+' : ''}${Number(clip.gain_db.toFixed(1))} dB`
      : null;

  // Vågform ur källfilen: avkodas en gång per URL (cache i wavePeaks) och ritas
  // om när region/bredd/färg/gain ändras (t.ex. vid trim, drag eller volym).
  useEffect(() => {
    let alive = true;
    const canvas = canvasRef.current;
    if (!canvas) return;
    void getSourceBuffer(sourceUrl).then((buf) => {
      if (!alive || !buf || !canvasRef.current) return;
      drawPeaks(canvasRef.current, buf, srcFrom, srcTo, color.wave, clip.gain_db ?? 0);
    });
    return () => {
      alive = false;
    };
  }, [sourceUrl, srcFrom, srcTo, width, color.wave, clip.gain_db]);

  return (
    <div
      data-clip-block
      onPointerDown={(e) => onPointerDown(e, 'move')}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerCancel}
      className={`absolute rounded-md border overflow-hidden select-none touch-none ${
        busy ? 'cursor-not-allowed' : dragging ? 'cursor-grabbing z-20 shadow-lg' : 'cursor-grab'
      } ${selected ? 'ring-2 ring-indigo-500 z-10' : ''} ${dragging ? (offTarget ? 'opacity-60' : 'opacity-90') : ''}`}
      style={{
        left: `${left}px`,
        width: `${Math.max(0, width)}px`,
        top: 12,
        bottom: 4,
        backgroundColor: color.bg,
        borderColor: color.border,
        color: color.text,
      }}
      title={`${clip.name || 'klipp'} — ${duration.toFixed(2)} s${gainLabel ? ` — ${gainLabel}` : ''}`}
    >
      <span className="flex items-center gap-1 px-1.5 pt-0.5 text-[10px] font-semibold leading-tight pointer-events-none">
        <span className="truncate">{clip.name || 'klipp'}</span>
        {gainLabel !== null && (
          <span className="shrink-0 rounded bg-black/10 px-1 text-[9px] font-bold tabular-nums">
            {gainLabel}
          </span>
        )}
      </span>
      {/* Canvas är ett element med inbyggt 2:1-förhållande — height:auto skulle
          ge 2:1 istället för blockets höjd, så höjden sätts explicit. */}
      <canvas
        ref={canvasRef}
        className="absolute left-0 pointer-events-none"
        style={{ top: 14, width: '100%', height: 'calc(100% - 16px)' }}
      />
      {/* Kanthandtag: trimma vänster/höger (minsta längd 0.05 s) */}
      <span
        onPointerDown={(e) => onPointerDown(e, 'trim-start')}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerCancel}
        className="absolute inset-y-0 left-0 w-1.5 cursor-ew-resize touch-none"
        title="Dra för att trimma klippets början"
      />
      <span
        onPointerDown={(e) => onPointerDown(e, 'trim-end')}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerCancel}
        className="absolute inset-y-0 right-0 w-1.5 cursor-ew-resize touch-none"
        title="Dra för att trimma klippets slutet"
      />
    </div>
  );
}