import type { EditOperation } from './types';

/** Svenska decimaler i visningstexten. */
function num(value: number | null | undefined, fallback: number): string {
  return String(value ?? fallback).replace('.', ',');
}

/**
 * Mänsklig, svensk beskrivning av en biblioteks-effekt för kedjelistan.
 * Saknade parametrar visas med motorns förval (samma som backend använder).
 */
export function describeOperation(op: EditOperation): string {
  switch (op.action) {
    case 'normalize':
      return `Normalisera (I ${num(op.loudness_i, -16)} LUFS, TP ${num(op.true_peak_db, -1.5)} dB, LRA ${num(op.loudness_range, 11)})`;
    case 'volume':
      return `Volym ${num(op.gain_db, 0)} dB`;
    case 'fade':
      return op.fade_type === 'out'
        ? `Fade out ${num(op.duration_sec, 1)} s`
        : `Fade in ${num(op.duration_sec, 1)} s`;
    case 'speed':
      return `Hastighet ×${num(op.speed_factor, 1)}`;
    case 'voice_enhance':
      return `Förbättra tal (HP ${num(op.highpass_freq, 80)} Hz, tröskel ${num(op.compressor_threshold_db, -18)} dB, kvot ${num(op.compressor_ratio, 3)}, I ${num(op.loudness_i, -16)} LUFS)`;
    case 'remove_silence':
      return `Ta bort tystnad (under ${num(op.silence_threshold_db, -40)} dB, ${num(op.silence_start_duration, 0.2)} s/${num(op.silence_stop_duration, 0.4)} s)`;
    case 'pitch':
      return `Tonhöjd ${num(op.pitch_semitones, 0)} halva toner`;
    case 'reverse':
      return 'Baklänges';
    case 'echo':
      return `Eko (${num(op.echo_delay_ms, 250)} ms, in ${num(op.echo_in_gain, 0.8)}, ut ${num(op.echo_out_gain, 0.9)}, decay ${num(op.echo_decay, 0.3)})`;
    case 'modulation': {
      const type = op.modulation_type ?? 'chorus';
      const labels: Record<string, string> = {
        chorus: 'Chorus', flanger: 'Flanger', aphaser: 'Aphaser',
        vibrato: 'Vibrato', tremolo: 'Tremolo',
      };
      const rateFallback: Record<string, number> = {
        chorus: 0.5, flanger: 0.5, aphaser: 0.5, vibrato: 5, tremolo: 5,
      };
      const depthFallback: Record<string, number> = {
        chorus: 8, flanger: 2, aphaser: 0.4, vibrato: 0.5, tremolo: 0.5,
      };
      return `${labels[type] ?? type} (${num(op.modulation_rate, rateFallback[type] ?? 0.5)} Hz, styrka ${num(op.modulation_depth, depthFallback[type] ?? 0.5)})`;
    }
    case 'distortion':
      return op.sample_rate
        ? `Bitcrusher (${num(op.crush_bits, 6)} bitar, ${num(op.sample_rate, 0)} Hz)`
        : `Bitcrusher (${num(op.crush_bits, 6)} bitar)`;
    case 'stereo_width':
      return `Stereobredd ${num(op.stereo_factor, 2)}`;
    case 'denoise':
      return `Brusreducering (${num(op.noise_reduction, 12)} dB, golv ${num(op.noise_floor_db, -50)} dB)`;
    case 'deesser':
      return `De-esser (intensitet ${num(op.deesser_intensity, 0.5)}, max ${num(op.deesser_max, 0.5)})`;
    case 'declick':
      return `Avklickning (fönster ${num(op.declick_window, 55)})`;
    case 'channel': {
      switch (op.channel_mode ?? 'stereo') {
        case 'mono': return 'Kanaler: till mono';
        case 'swap': return 'Kanaler: byt vänster/höger';
        case 'extract': return `Kanaler: extrahera kanal ${num(op.channel_index, 0)}`;
        default: return 'Kanaler: till stereo';
      }
    }
    default:
      return op.action;
  }
}
