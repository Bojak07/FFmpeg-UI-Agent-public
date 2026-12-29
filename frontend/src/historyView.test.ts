// Enhetstester för ren view-logik (historyView.ts): trunkering av citade namn,
// split av den sammanslagna tidslinjen i Chatt/Ändringar, stegets läge ur
// undo_index (som API:t levererar exakt) och tidsetikett.
import { describe, it, expect } from 'vitest';
import {
  splitTimeline,
  stepState,
  truncateQuotedNames,
  formatTime,
} from './historyView';
import type { BrainstormMessage, ChatEntry } from './types';

function entry(summary: string, prompt?: string, ts?: number): ChatEntry {
  return { summary, prompt: prompt ?? null, ts };
}
function brainstorm(prompt: string, reply: string, ts?: number): BrainstormMessage {
  return { prompt, reply, ts };
}

describe('truncateQuotedNames', () => {
  it('kort citat lämnas orört', () => {
    expect(truncateQuotedNames("Tog bort klipp 'intro.wav'")).toBe("Tog bort klipp 'intro.wav'");
  });

  it('långt citat trunkeras till max-tecken + …', () => {
    const long = 'a'.repeat(40);
    expect(truncateQuotedNames(`Justerade volymen på klipp '${long}' (-3 dB)`)).toBe(
      `Justerade volymen på klipp '${'a'.repeat(30)}…' (-3 dB)`,
    );
  });

  it('citat på exakt max-längd lämnas orört', () => {
    const exact = 'b'.repeat(30);
    expect(truncateQuotedNames(`Klipp '${exact}'`)).toBe(`Klipp '${exact}'`);
  });

  it('flera citat trunkeras oberoende av varandra', () => {
    const out = truncateQuotedNames(`Mergade 'kort.wav' med '${'c'.repeat(35)}'`);
    expect(out).toBe(`Mergade 'kort.wav' med '${'c'.repeat(30)}…'`);
  });

  it('text utan citat lämnas orörd', () => {
    const text = 'Inga citat här — bara vanlig text 123.';
    expect(truncateQuotedNames(text)).toBe(text);
  });

  it('öppet citat utan matchande slutcitat trunkeras inte', () => {
    const text = "Tog bort klipp 'öppet";
    expect(truncateQuotedNames(text)).toBe(text);
  });
});

describe('splitTimeline', () => {
  const history: ChatEntry[] = [
    entry('Manuellt steg utan prompt'), // step 0, utan ts
    entry('Sänkte volymen', 'Sänk volymen', 100), // step 1, AI-turn
    entry('Tog bort tystnaden', undefined, 200), // step 2, manuellt
  ];

  it('manuella steg (utan prompt) finns inte i chatten', () => {
    const { chat } = splitTimeline(history, [], null);
    expect(chat.map((t) => t.prompt)).toEqual(['Sänk volymen']);
  });

  it('AI-turns och brainstorm båda ingår i chatten', () => {
    const { chat } = splitTimeline(history, [brainstorm('Idé?', 'Svar', 150)], null);
    expect(chat.map((t) => t.mode)).toEqual(['edit', 'brainstorm']);
  });

  it('bakgrundsjobb från Redigera behåller edit-mode i chatten', () => {
    const jobTurn = { ...brainstorm('Konvertera biblioteket', 'Startade konvertering', 150), mode: 'edit' as const };
    const { chat } = splitTimeline([], [jobTurn], null);
    expect(chat.map((t) => t.mode)).toEqual(['edit']);
  });

  it('Ändringar innehåller alla history-steg (manuella och AI) i ordning', () => {
    const { changes } = splitTimeline(history, [brainstorm('Idé?', 'Svar', 150)], null);
    expect(changes.map((c) => c.step)).toEqual([0, 1, 2]);
    expect(changes.map((c) => c.text)).toEqual([
      'Manuellt steg utan prompt',
      'Sänkte volymen',
      'Tog bort tystnaden',
    ]);
  });

  it('entries utan ts hamnar först i chatten', () => {
    const gammal = brainstorm('Gammal fråga', 'Gammalt svar'); // utan ts
    const { chat } = splitTimeline(history, [gammal], null);
    expect(chat.map((t) => t.prompt)).toEqual(['Gammal fråga', 'Sänk volymen']);
  });

  it('vid lika tid behålls ordningen history-före-brainstorm (stabil sort)', () => {
    const h: ChatEntry[] = [entry('AI-svar', 'Prompt', 500)];
    const b: BrainstormMessage[] = [brainstorm('Brainstorm', 'Svar', 500)];
    const { chat } = splitTimeline(h, b, null);
    expect(chat.map((t) => t.mode)).toEqual(['edit', 'brainstorm']);
  });

  it('stegets läge i Ändringar speglar undoIndex', () => {
    const { changes } = splitTimeline(history, [], 1);
    expect(changes.map((c) => c.state)).toEqual(['applied', 'current', 'undone']);
  });

  it('ts bärs med för tidsetikett — null utan ts', () => {
    const { changes } = splitTimeline(history, [], null);
    expect(changes.map((c) => c.ts)).toEqual([null, 100, 200]);
  });
});

describe('stepState', () => {
  it('undo_index = -1: alla steg är ångrade/gör om', () => {
    expect([0, 1, 2].map((i) => stepState(i, -1))).toEqual(['undone', 'undone', 'undone']);
  });

  it('undo_index = 0: första steget är aktuellt, senare steg ångrade/gör om', () => {
    expect([0, 1, 2].map((i) => stepState(i, 0))).toEqual(['current', 'undone', 'undone']);
  });

  it('undo_index i mitten: tidigare tillämpade, current aktuellt, senare ångrade', () => {
    expect([0, 1, 2, 3].map((i) => stepState(i, 2))).toEqual([
      'applied',
      'applied',
      'current',
      'undone',
    ]);
  });

  it('undo_index = sista steget: inga ångrade', () => {
    expect([0, 1, 2].map((i) => stepState(i, 2))).toEqual(['applied', 'applied', 'current']);
  });

  it('okänt undo_index (null) → inget läse påstås', () => {
    expect([0, 1].map((i) => stepState(i, null))).toEqual(['applied', 'applied']);
  });
});

// Regression för den rapporterade buggen: med exakt undo_index från API:t ska
// "Nu"-markören finnas även efter ångra (den försvann när positionen kunde
// härledas ur can_undo/can_redo → null → inga markeringar alls).
describe('regression: Nu/Ångrad med exakt undo_index', () => {
  const steg: ChatEntry[] = Array.from({ length: 10 }, (_, i) => entry(`Steg ${i}`, undefined, i + 1));

  it('10 steg, undo_index = 9 (ingen ångra utförd): sista steget är current, inga undone', () => {
    const { changes } = splitTimeline(steg, [], 9);
    expect(changes.map((c) => c.state)).toEqual([
      'applied', 'applied', 'applied', 'applied', 'applied',
      'applied', 'applied', 'applied', 'applied', 'current',
    ]);
    expect(changes.filter((c) => c.state === 'undone')).toHaveLength(0);
  });

  it('10 steg, undo_index = 8 (en ångra): steg 8 är current och steg 9 Ångrad', () => {
    const { changes } = splitTimeline(steg, [], 8);
    expect(changes.map((c) => c.state)).toEqual([
      'applied', 'applied', 'applied', 'applied', 'applied',
      'applied', 'applied', 'applied', 'current', 'undone',
    ]);
  });

  it('undo_index = -1 (inget tillämpat): alla steg är undone, inget current', () => {
    const { changes } = splitTimeline(steg, [], -1);
    expect(changes.map((c) => c.state)).toEqual(Array(10).fill('undone'));
    expect(changes.some((c) => c.state === 'current')).toBe(false);
  });
});

describe('formatTime', () => {
  it('saknad ts → ingen tidsetikett', () => {
    expect(formatTime(null)).toBeNull();
    expect(formatTime(undefined)).toBeNull();
  });

  it('epoch-sekunder → kort HH:MM-format', () => {
    // timezone-oberoende: formatet kontrolleras, inte klockslaget
    const ts = Date.UTC(2026, 11, 18, 10, 30) / 1000;
    expect(formatTime(ts)).toMatch(/^\d{2}:\d{2}$/);
  });
});