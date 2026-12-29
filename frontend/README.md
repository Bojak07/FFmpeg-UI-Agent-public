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
| `npm run test` | Vitest (en gång) |
| `npm run test:watch` | Vitest i watch-läge |
| `npm run preview` | Serverar produktionsbygget lokalt |
| `npm run lint` | Oxlint |

## Struktur

```
src/
  App.tsx                       API-anrop + app-tillstånd (projekt, klipp, markeringar)
  main.tsx                      React-mount
  types.ts                       Typer som speglar backendens API-svar
  index.css                      Endast @import "tailwindcss"
  audioMeter.ts                  Delad AudioContext + master-nivåavläsning
  historyView.ts                 Samlar history + chat till en chatttråd (splitTimeline)
  libraryFilters.ts              Sök-/filterlogik för ljudbiblioteket
  snap.ts                        Snapping till BPM-grid och klippekantar
  utils.ts                       Delade hjälpfunktioner (t.ex. truncateQuotedNames)
  wavePeaks.ts                   Avkodar källfiler till vågform-peaks (cache per URL)
  *.test.ts                      Vitest-tester för historyView, libraryFilters, snap,
                                 utils och wavePeaks
  components/
    Timeline.tsx                  DAW-tidslinjen: spårhuvuden, linjal, klipp, markeringar
    ClipBlock.tsx                 Klippblock med vågform (peaks ur källfilen)
    AudioHost.tsx                 Dold WaveSurfer-ljudmotor per spår (1 px, opacity 0)
    TransportBar.tsx              Play/pausa, seek, loop, spellhastighet, master-mätare
    TopBar.tsx                    Uppladdning, Ångra/Gör om, exportmeny
    EditToolbar.tsx               Manuella FFmpeg-knappar (POST /edit)
    AIPanel.tsx                   AI-chatt (Brainstorming/Redigera) + Ändringar-flik
    LibraryDialog.tsx             Globalt ljudbibliotek (inkl. konverteringsjobb)
    LibraryEffectsPanel.tsx       Effekter på hela biblioteksfiler (bakgrundsjobb)
    LibraryJobStatus.tsx          Status och ZIP-nedladdning för biblioteksjobb
    LlmSettingsDialog.tsx         LLM-leverantör/modelinställningar
    MergeDialog.tsx               Bekräfta sammanslagning av spår
    ErrorBoundary.tsx             Felgräns för hela editorn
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
404). För lokal utveckling räcker `npm run dev`.
