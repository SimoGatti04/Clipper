# Clipper — Agent Entry Point

Questo file è un router della documentazione, non una sostituzione delle regole specialistiche.

## Authority

- Le istruzioni esplicite del proprietario nella sessione prevalgono sulle convenzioni del repository.
- In un workspace dotato di `development-environment`, applicare anche le sue regole specialistiche di version control, sicurezza, testing, configurazione, documentazione, struttura e protocollo agenti.
- In un clone esterno, dove `development-environment` non è disponibile, valgono i documenti architetturali, decisionali e operativi inclusi in questo repository.

## Decisioni approvate

- [ADR-0001 — Reuse-first](docs/decisions/ADR-0001-reuse-first.md): valutare e riusare componenti esistenti prima di costruire capacità non banali.
- [ADR-0002 — Repository unica pubblica](docs/decisions/ADR-0002-public-unified-repository.md): CLI Python, app iOS e documentazione in una sola repository.
- [ADR-0003 — Scelte di pubblicazione](docs/decisions/ADR-0003-public-release-choices.md): MIT per il codice originale e l'AppIcon originale A «Clip Stack», copyright 2026 Simone Gatti, clean genesis Git. Repository, bundle ID e target tecnici restano invariati; commit/push richiedono autorizzazioni separate.
- Nessuna funzionalità candidata nella matrice reuse-first è approvata automaticamente.

## Leggere prima di lavorare

1. [README](README.md) — installazione, configurazione e uso.
2. [STATUS](docs/STATUS.md) — stato verificato, blocchi e limiti.
3. [ARCHITECTURE](docs/ARCHITECTURE.md) — componenti e confini.
4. [ROADMAP](docs/ROADMAP.md) — sequenza dei gate.
5. [Matrice reuse-first](docs/research/REUSE-ASSESSMENT.md) — aree R-01…R-18 e decisioni di prodotto.
6. [Indice ADR](docs/decisions/README.md).
7. [Componenti di terzi](THIRD_PARTY_NOTICES.md).
8. [AppIcon](docs/design/APPICON-INTEGRATION.md) e [Clean Genesis](docs/operations/CLEAN-GENESIS.md) quando si lavora sui gate di pubblicazione.

## Regole operative

- Non assumere che il codice o una capacità upstream funzionino: verifica codice, contratti e deployment senza modificare servizi.
- Non leggere, stampare, copiare o versionare segreti, configurazioni locali, registri reali, media o metadati personali.
- Non accedere a Fireshare, Jellyfin, IGDB, SteamGridDB, Ollama o media reali senza un task esplicito e un ambiente autorizzato.
- Non usare asset di provenienza o diritti non verificati. La grafica A «Clip Stack» e la sua licenza MIT sono approvate e documentate in `PROVENANCE.md`.
- Non creare commit, remote, cambiare visibilità o pubblicare senza autorizzazione separata. La licenza è pronta, ma il gate Git resta aperto.
- Preservare l'originale, gli snapshot e i checkpoint privati; non riscriverne storia o metadati.
- Distinguere sempre **fatto verificato**, **ipotesi**, **desiderio di prodotto**, **PASS**, **FAIL**, **NOT RUN** e **UNAVAILABLE**.
- Registrare le decisioni importanti in ADR e aggiornare STATUS e ROADMAP; non implementare funzionalità non richieste.
