// Ren view-logik för AI-panelens två flikar (Chatt/Ändringar): den sammanslagna
// tidslinjen (history + brainstorm), trunkering av namn i summarier och stegets
// läge ur undo_index (som backendn exponerar direkt). Extraherad ur AIPanel.tsx
// så att logiken går att enhetstesta utan React/DOM.

import type { BrainstormIdea, BrainstormMessage, ChatEntry } from './types';

export type ChatMode = 'brainstorm' | 'edit';

/** Ett konversationsinlägg i Chatt-fliken — AI-turn (Redigera eller Brainstorming). */
export interface ChatTurn {
  /** Epoch-sekunder; null = gammalt inlägg utan ts (sorteras tidigast) */
  ts: number | null;
  mode: ChatMode;
  prompt: string;
  reply: string;
  ideas?: BrainstormIdea[];
}

/** Stegets läge i Ändringar-fliken, härlett ur index mot undo_index. */
export type StepState = 'applied' | 'current' | 'undone';

/** Ett steg i Ändringar-fliken — alla history-entryn (manuella eller AI-turns). */
export interface ChangeStep {
  /** Position i history — jämförs mot undo_index för att härleda läget */
  step: number;
  /** Epoch-sekunder; null = gammalt entry utan ts (saknar tidsetikett) */
  ts: number | null;
  /** Summarietext (AI-turnens summary är svaret i chatten) */
  text: string;
  state: StepState;
}

/** Stegets läge rent ur index mot undo_index: i > undo_index = ångrad/gör om,
 *  i === undo_index = aktuellt (senast tillämpade steg), annars tillämpat.
 *  undoIndex === null är bara ett defensivt fallback om API:fältet saknas —
 *  då gissas inget och allt visas som tillämpat. */
export function stepState(index: number, undoIndex: number | null): StepState {
  if (undoIndex === null) return 'applied';
  if (index > undoIndex) return 'undone';
  if (index === undoIndex) return 'current';
  return 'applied';
}

/** Trunkerar citade namn-segment ('...') som är längre än ~30 tecken till ~30
 *  tecken + "…". Bara visning — lagrad data rör aldrig. Används på history-
 *  summarier i Ändringar-listan och AI-edit-turns svar i chatten (aldrig på
 *  brainstorm-svar). */
export function truncateQuotedNames(text: string, max = 30): string {
  return text.replace(/'([^']*)'/g, (match, name: string) =>
    name.length > max ? `'${name.slice(0, max)}…'` : match,
  );
}

/** Kort svensk tid (HH:MM) ur epoch-sekunder; null utan giltig ts
 *  (gamla entries saknar tidsetikett). */
export function formatTime(ts: number | null | undefined): string | null {
  if (ts === null || ts === undefined || !Number.isFinite(ts)) return null;
  return new Date(ts * 1000).toLocaleTimeString('sv-SE', { hour: '2-digit', minute: '2-digit' });
}

/** Den sammanslagna tidslinjen — history (Redigera-logg + manuella steg) och
 *  brainstorm-loggen — splittrad på AI-panelens två flikar:
 *  Chatt = enbart konversation (AI-turns + brainstorm; manuella steg utan
 *  prompt och bakgrundsjobb exkluderas), Ändringar = alla history-steg med läget ur undoIndex. Sorteringsreglerna är desamma som den gamla tråden: entries utan
 *  ts (gamla) hamnar tidigast, och sorteringsstabiliteten bevarar ordningen
 *  history-före-brainstorm vid exakt lika tid. */
export function splitTimeline(
  history: ChatEntry[],
  brainstorm: BrainstormMessage[],
  undoIndex: number | null,
): { chat: ChatTurn[]; changes: ChangeStep[] } {
  type Merged = { sortTs: number; turn?: ChatTurn; change?: ChangeStep };
  const merged: Merged[] = [];
  history.forEach((h, i) => {
    const sortTs = h.ts ?? 0;
    if (h.prompt) {
      merged.push({
        sortTs,
        turn: { ts: h.ts ?? null, mode: 'edit', prompt: h.prompt, reply: h.summary },
      });
    }
    merged.push({
      sortTs,
      change: { step: i, ts: h.ts ?? null, text: h.summary, state: stepState(i, undoIndex) },
    });
  });
  for (const m of brainstorm) {
    // Bakgrundsjobb (t.ex. bibliotekskonvertering) hör till biblioteksdialogen,
    // inte till konversationshistoriken i Chatt.
    if (m.mode === 'edit') continue;
    merged.push({
      sortTs: m.ts ?? 0,
      turn: {
        ts: m.ts ?? null,
        mode: m.mode ?? 'brainstorm',
        prompt: m.prompt,
        reply: m.reply,
        ideas: m.ideas,
      },
    });
  }
  merged.sort((a, b) => a.sortTs - b.sortTs);
  const chat: ChatTurn[] = [];
  const changes: ChangeStep[] = [];
  for (const m of merged) {
    if (m.turn) chat.push(m.turn);
    if (m.change) changes.push(m.change);
  }
  return { chat, changes };
}