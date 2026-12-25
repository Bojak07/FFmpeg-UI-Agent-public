import type { EditOperation, EditPlan, Selection } from '../types';

interface EditToolbarProps {
  onEdit: (plan: EditPlan) => void;
  selection: Selection | null;
  disabled: boolean;
  /** Aktivt valt klipp (id) — manuella operationer riktas mot det när det är satt */
  selectedClipId: string | null;
  onSplitClip: () => void;
  onDeleteClip: () => void;
  onOpenMerge: () => void;
  canMerge: boolean;
}

interface ToolButton {
  label: string;
  plan: EditPlan;
  /** Kräver valt klipp eller markering (backendns målregler annars) */
  needsTarget?: boolean;
}

const TOOLBAR_BUTTONS: ToolButton[] = [
  {
    label: 'Trimma till markering',
    needsTarget: true,
    plan: {
      summary: 'Trimmade ljudet till markerat intervall',
      operations: [{ action: 'trim', start_sec: 0, end_sec: 1 }],
    },
  },
  {
    label: 'Klipp bort markering',
    needsTarget: true,
    plan: {
      summary: 'Klipp bort markerat intervall',
      operations: [{ action: 'cut', start_sec: 0, end_sec: 1 }],
    },
  },
  {
    label: 'Normalisera volym',
    plan: {
      summary: 'Normaliserade volymen',
      operations: [{ action: 'normalize' }],
    },
  },
  {
    label: 'Fade In (1.5s)',
    plan: {
      summary: 'Lade till fade in (1.5s)',
      operations: [{ action: 'fade', fade_type: 'in', duration_sec: 1.5 }],
    },
  },
  {
    label: 'Fade Out (1.5s)',
    plan: {
      summary: 'Lade till fade out (1.5s)',
      operations: [{ action: 'fade', fade_type: 'out', duration_sec: 1.5 }],
    },
  },
  {
    label: 'Förbättra tal',
    plan: {
      summary: 'Förbättrade talet',
      operations: [{ action: 'voice_enhance' }],
    },
  },
];

/** Delad knappstil — kompakt (text-xs, stram padding) så verktygsraden tar mindre plats */
const BTN =
  'rounded-md px-2 py-1 text-xs font-medium bg-white border border-slate-200 text-slate-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors shadow-sm';
const BTN_INDIGO = 'hover:bg-indigo-50 hover:border-indigo-300 hover:text-indigo-700';
const BTN_ROSE = 'hover:bg-rose-50 hover:border-rose-300 hover:text-rose-700';

export function EditToolbar({
  onEdit,
  selection,
  disabled,
  selectedClipId,
  onSplitClip,
  onDeleteClip,
  onOpenMerge,
  canMerge,
}: EditToolbarProps) {
  const hasTarget = selectedClipId !== null || selection !== null;

  const handleClick = (btn: ToolButton) => {
    const plan: EditPlan = {
      ...btn.plan,
      operations: btn.plan.operations.map((op) => {
        let next: EditOperation = { ...op };
        // Valt klipp har högst prioritet i backendns målregler (clip_id > region > alla)
        if (selectedClipId) next.clip_id = selectedClipId;
        if (selection && (op.action === 'trim' || op.action === 'cut')) {
          next.start_sec = selection.start;
          next.end_sec = selection.end;
        }
        return next;
      }),
    };
    onEdit(plan);
  };

  return (
    <div className="flex flex-wrap gap-1.5 px-1">
      <button
        onClick={onSplitClip}
        disabled={disabled || selectedClipId === null}
        title={
          selectedClipId
            ? 'Delar det valda klippet i två vid playhead'
            : 'Välj ett klipp först (klicka på ett klippblock)'
        }
        className={`${BTN} ${BTN_INDIGO}`}
      >
        Dela klipp
      </button>
      <button
        onClick={onDeleteClip}
        disabled={disabled || selectedClipId === null}
        title={
          selectedClipId
            ? 'Tar bort det valda klippet (går att ångra)'
            : 'Välj ett klipp först (klicka på ett klippblock)'
        }
        className={`${BTN} ${BTN_ROSE}`}
      >
        Ta bort klipp
      </button>
      {TOOLBAR_BUTTONS.map((btn) => {
        const isEnabled = !disabled && (!btn.needsTarget || hasTarget);
        return (
          <button
            key={btn.label}
            onClick={() => handleClick(btn)}
            disabled={!isEnabled}
            title={
              btn.needsTarget && !hasTarget
                ? 'Välj ett klipp eller markera ett intervall i vågformen först'
                : btn.label
            }
            className={`${BTN} ${BTN_INDIGO}`}
          >
            {btn.label}
          </button>
        );
      })}
      <button
        onClick={onOpenMerge}
        disabled={disabled || !canMerge}
        title={canMerge ? 'Välj spår vars klipp ska slås ihop till det första spåret' : 'Minst två spår med klipp krävs'}
        className={`${BTN} ${BTN_INDIGO}`}
      >
        Slå ihop spår…
      </button>
    </div>
  );
}