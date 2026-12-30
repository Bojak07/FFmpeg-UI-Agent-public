export interface ClipState {
  id: string;
  track_id: string;
  /** Visningsnamn (källfilens namn) */
  name: string;
  /** Workspace-relativ sökväg till källfilen — för vågform i klippblocket (/files/…) */
  source_path: string;
  /** Placering i spårets lokala tid (sekunder) */
  start: number;
  /** Sekunder in i källfilen (0 = från början) */
  trim_in: number;
  /** Sluttid i källfilen (0 = källans slut) */
  trim_out: number;
  /** Beräknad längd av backend — klienten räknar aldrig ut den */
  duration: number;
  gain_db: number | null;
  fade_type: 'in' | 'out' | null;
  fade_sec: number | null;
}

/** Ett steg i redigeringshistoriken — AI-turns har även prompt (chat-vyn) */
export interface ChatEntry {
  summary: string;
  prompt: string | null;
  /** Tidsstämpel för ordning i den gemensamma tråden (saknas på gamla entries) */
  ts?: number | null;
}

/** En genomförbar idé som knapp under ett brainstorm-svar */
export interface BrainstormIdea {
  label: string;
  prompt: string;
}

/** Ett brainstorming-meddelande (chat-läget som inte redigerar något) */
export interface BrainstormMessage {
  /** Finns bara på gamla meddelanden — chatten är numera projektgemensam */
  track_id?: string;
  prompt: string;
  reply: string;
  ideas?: BrainstormIdea[];
  /** Bakgrundsjobb markeras som edit och visas inte i Chatt; äldre chat-entries är brainstorm. */
  mode?: 'brainstorm' | 'edit';
  /** Tidsstämpel för ordning i den gemensamma tråden (saknas på gamla meddelanden) */
  ts?: number | null;
}

export interface TrackState {
  id: string;
  name: string;
  /** Namnet på den senaste importerade ljudkällan (tomt utan klipp) */
  source_name: string;
  /** Fördröjning i sekunder — spåret börjar spela vid denna globala tid */
  offset: number;
  /** Projektnivå, kopierad in per spår för UI-komfort */
  can_undo: boolean;
  can_redo: boolean;
  duration: number;
  audio_url: string | null;
  clips: ClipState[];
  muted: boolean;
  solo: boolean;
  volume: number;
}

/** PATCH-body för att ändra/flytta/trimma ett klipp */
export interface ClipPatch {
  start_sec?: number;
  track_id?: string;
  trim_in?: number;
  trim_out?: number;
}

export interface ProjectState {
  project_id: string;
  name: string;
  tracks: TrackState[];
  /** Index för senaste tillämpade steg i history (−1 = inget tillämpat) */
  undo_index: number;
  /** Global redigeringshistorik (AI-turns har även prompt — chat-vyn) */
  history: ChatEntry[];
  chat: BrainstormMessage[];
}

export interface ProjectSummary {
  id: string;
  name: string;
  created_at: number;
  updated_at: number;
  track_count: number;
}

export interface EditOperation {
  action: string;
  start_sec?: number | null;
  end_sec?: number | null;
  gain_db?: number | null;
  fade_type?: string | null;
  duration_sec?: number | null;
  speed_factor?: number | null;
  pitch_semitones?: number | null;
  echo_delay_ms?: number | null;
  modulation_type?: 'chorus' | 'flanger' | 'aphaser' | 'vibrato' | 'tremolo' | null;
  crush_bits?: number | null;
  sample_rate?: number | null;
  stereo_factor?: number | null;
  channel_mode?: 'mono' | 'stereo' | 'swap' | 'extract' | null;
  channel_index?: number | null;
  /** Konfigurerbara effektparametrar — saknat/null = motorns förval */
  loudness_i?: number | null;
  true_peak_db?: number | null;
  loudness_range?: number | null;
  highpass_freq?: number | null;
  compressor_threshold_db?: number | null;
  compressor_ratio?: number | null;
  silence_threshold_db?: number | null;
  silence_start_duration?: number | null;
  silence_stop_duration?: number | null;
  echo_in_gain?: number | null;
  echo_out_gain?: number | null;
  echo_decay?: number | null;
  modulation_rate?: number | null;
  modulation_depth?: number | null;
  noise_reduction?: number | null;
  noise_floor_db?: number | null;
  deesser_intensity?: number | null;
  deesser_max?: number | null;
  declick_window?: number | null;
  /** Spår-id:n att slå ihop (endast för merge-action) */
  track_ids?: string[] | null;
  /** Biblioteksfil att placera (endast för place-action) */
  lib_id?: string | null;
  /** Bakgrundsjobb för bibliotekskonvertering */
  target_format?: 'wav' | 'mp3' | 'flac' | 'ogg' | 'opus' | 'm4a';
  lib_ids?: string[] | null;
  folder?: string | null;
  /** Målspår: befintligt spår-id eller new_<n> (place/move); annars vilket
   *  spår region-/overall-målet gäller (utan track_id gäller aktivt spår) */
  track_id?: string | null;
  /** Klipp att redigera (högsta prioritet i backendns målregler) */
  clip_id?: string | null;
}

export interface LibraryEntry {
  id: string;
  name: string;
  duration: number;
  added_at: number;
  /** Biblioteksrelativ sökväg — kan innehålla undermapp (mappimport) */
  filename: string;
  /** Mappen som filen kom från (tom för filer utan mapp) */
  folder: string;
}

export interface LibraryJobFile {
  /** Biblioteksrelativ källfil (normaliserad WAV) */
  source: string;
  /** Exakt sökväg för filen i ZIP-arkivet */
  output: string;
  status: 'pending' | 'running' | 'completed' | 'failed';
  error: string | null;
}

export interface LibraryJob {
  id: string;
  status: 'pending' | 'running' | 'completed' | 'failed';
  total: number;
  completed: number;
  failed: number;
  error: string | null;
  created_at: number;
  finished_at: number | null;
  download_url: string | null;
  /** 'original' betyder att varje fil får formatet från sitt originalnamn. */
  format: 'wav' | 'mp3' | 'flac' | 'ogg' | 'opus' | 'm4a' | 'original';
  kind: 'convert' | 'effect';
  operations: EditOperation[];
  files: LibraryJobFile[];
}

export interface EditPlan {
  summary: string;
  operations: EditOperation[];
}

export interface Selection {
  start: number;
  end: number;
}

export interface Marker extends Selection {
  id: string;
}

export type GridDivision = 'auto' | 4 | 8 | 16;

export interface MixerPatch {
  muted?: boolean;
  solo?: boolean;
  volume?: number;
  offset?: number;
}

/** Gällande LLM-leverantörskonfig (GET /api/llm/config) — nyckeln returneras aldrig */
export interface LlmConfig {
  base_url: string;
  model: string;
  has_api_key: boolean;
  configured: boolean;
}