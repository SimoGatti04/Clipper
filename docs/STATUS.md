# Clipper — Stato

**Ultimo aggiornamento:** 2026-10-29. **Ambito:** candidate monorepo privata; nessun commit, remote o pubblicazione.

## Gate corrente

- **R08 CLI QA:** PASS sulle regressioni sintetiche; 39/39 test e 28/28 fault injection riferiti dal QA indipendente. R09-A/R09-B hanno rieseguito i 39 test sul solo export staged.
- **R09-A packaging:** predisposti package Python, console script, documentazione pubblicabile, notices, `.gitignore` e piano per AppIcon/Clean Genesis. Nessun commit creato.
- **R09-B AppIcon:** **COMPLETE nella candidate privata**. L'asset A «Clip Stack» è integrato dal master SVG verificato, il nome visualizzato è «Clip Stack» e `actool`, build Xcode e test iOS sono PASS da export staged. I 46 PNG legacy restano esclusi.
- **R09-C diritti e metadata:** **COMPLETE / LEGAL METADATA READY FOR INDEPENDENT RELEASE QA**. `LICENSE` MIT applicata al codice originale e all'icona A, provenance e notices aggiornati, `pyproject.toml` include i license file. Export cleanroom di 69 file: 39/39 test CLI, packaging/install, build-for-testing, test iOS e scansione Infisical dei soli file staged PASS.
- **R10 Clean Genesis:** **NOT STARTED**. Richiede identità Git pubblica, repository target, autorizzazioni separate e scansione della nuova storia. Il gate LICENSE è chiuso.
- **Pubblicazione:** non eseguita; il gate M4 resta bloccato dai controlli Git e dalle autorizzazioni.

## Verifiche disponibili

- test Python sintetici, senza Fireshare, Jellyfin, IGDB, SteamGridDB, Ollama o media reali;
- import e installazione del pacchetto `clipper` in un ambiente pulito;
- build sdist/wheel e controllo dei metadata di licenza;
- build Xcode non firmata dall'export staged con AppIcon «Clip Stack»: PASS; `Assets.car`, `CFBundleIcons` e `CFBundleDisplayName = Clip Stack` presenti; test iOS PASS su iPhone 18 Pro (4 test ID, 7 esecuzioni, 0 failure);
- scansione Infisical dei soli file staged. La scansione della nuova cronologia resta a R10.

## Aperti / non pubblicabili

- **Git:** identità autore/committer pubblica, owner e nome del repository GitHub, remote e autorizzazione al push sono ancora aperti.
- **QA release:** l'ultimo controllo indipendente deve essere eseguito sul contenuto finale, inclusi LICENSE, packaging e export staged.
- **Test iOS:** la suite è PASS tecnicamente ma resta composta in larga parte da test placeholder; non è una QA funzionale completa.
- **Servizi live:** i contratti della Fireshare installata e i test end-to-end non sono stati verificati in questa attività.
- **Asset storici:** i 46 PNG legacy restano locali, ignorati e fuori dalla distribuzione.

## Riferimenti

- [Architettura](ARCHITECTURE.md)
- [Roadmap](ROADMAP.md)
- [Decisioni](decisions/README.md)
- [Ricerca reuse-first](research/REUSE-ASSESSMENT.md)
- [Stato licenza](operations/LICENSE-STATUS.md)
- [Integrazione AppIcon](design/APPICON-INTEGRATION.md)
- [Clean Genesis](operations/CLEAN-GENESIS.md)
