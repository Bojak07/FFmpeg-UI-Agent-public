# Frontend — AI-driven Ljudredigerare

React + TypeScript (Vite) + Tailwind CSS v4. Se rot-`README.md` för hela
projektet och `AGENTS.md` för kodregler.

## Komma igång

```bash
npm install
npm run dev      # http://localhost:5173 — kräver backend på port 8000
```

`vite.config.ts` proxar `/api` och `/files` till `http://localhost:8000`, så
`API_BASE` i `src/App.tsx` lämnas tom sträng.

## Skript

| Kommando | Effekt |
|---|---|
| `npm run dev` | Utveckling med HMR |
| `npm run build` | `tsc -b` + `vite build` |
| `npm run preview` | Serverar produktionsbygget lokalt |
| `npm run lint` | Oxlint |

## Struktur

```
src/
  App.tsx                       API-anrop + app-tillstånd (projekt, klipp, markeringar)
  types.ts                       Typer som speglar backendens API-svar
  index.css                      Endast @import "tailwindcss"
  components/
    Timeline.tsx                  DAW-tidslinjen: spårhuvuden, linjal, klipp, markeringar
    ClipBlock.tsx                 Klippblock med vågform (peaks ur källfilen)
    AudioHost.tsx                 Dold WaveSurfer-ljudmotor per spår (1 px, opacity 0)
    TransportBar.tsx              Play/pausa, seek, loop, spellhastighet, master-mätare
    TopBar.tsx                    Uppladdning, Ångra/Gör om, exportmeny
    EditToolbar.tsx               Manuella FFmpeg-knappar (POST /edit)
    AIPanel.tsx                   AI-chatt (Brainstorming/Redigera) + Ändringar-flik
    LibraryDialog.tsx             Globalt ljudbibliotek
    LlmSettingsDialog.tsx         LLM-leverantör/modelinställningar
```

## Noteringar

- **Ingen `tailwind.config.js` / `postcss.config.js`** — Tailwind v4 konfigureras
  via `@tailwindcss/vite`-plugin och `@import "tailwindcss"`.
- **Strikta tsconfig-inställningar:** `verbatimModuleSyntax`, `erasableSyntaxOnly`,
  `noUnusedLocals`, `noUnusedParameters`. Använd `import type` för typer; inga enums.
- **WaveSurfer är en dold ljudmotor** (`AudioHost`, 1 px med `opacity 0`) — ingen
  vågforms-UI per spår. Scroll/zoom/px ägs av `Timeline`; `ws.zoom()`,
  `getScroll()` och `RegionsPlugin` används inte längre.
- **Cache-bust:** backendens `audio_url` innehåller redan `?v=<filens mtime>` —
  frontend laddar URL:en oförändrat (ingen egen `?v=`-append); reload-effekten
  nycklas på `audioUrl + duration`.

## Produktionsbygget

`npm run build` skriver till `dist/`. Backendn serverar *inte* `dist/` — vid
delad drift måste `dist/` ligga bakom en statisk server/webbserver som även
proxar `/api` och `/files` till API:t (annars blir `audio_url` från backend
404). För MVP räcker `npm run dev`.
