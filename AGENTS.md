# Clipper — Agent Entry Point

Questo file è un router della documentazione, non una sostituzione delle regole specialistiche.

## Authority

- Le istruzioni esplicite del proprietario nella sessione prevalgono sulle convenzioni del repository.
- Le regole condivise del contesto di lavoro restano applicabili; questo repository documenta solo le convenzioni e i vincoli specifici di Clipper.
- In ogni clone, i documenti architetturali, decisionali e operativi inclusi in questo repository definiscono le convenzioni portabili del progetto.

## Decisioni approvate

- [ADR-0001 — Reuse-first](docs/decisions/ADR-0001-reuse-first.md): valutare e riusare componenti esistenti prima di costruire capacità non banali.
- [ADR-0002 — Repository unica pubblica](docs/decisions/ADR-0002-public-unified-repository.md): CLI Python, app iOS e documentazione in una sola repository.
- [ADR-0003 — Scelte di pubblicazione](docs/decisions/ADR-0003-public-release-choices.md): MIT per il codice originale e l'AppIcon originale A «Clip Stack», copyright 2026 Simone Gatti, clean genesis Git. Repository, bundle ID e target tecnici restano invariati; commit/push richiedono autorizzazioni separate.
- [ADR-0005 — R1 Core locale e flusso affidabile](docs/decisions/ADR-0005-r1-core-and-workflow.md): architettura e invarianti approvati per stage 0; gli incrementi F1 locali sono in corso, R1 non è completo e le prove offline non attestano validazione live (vedi STATUS).
- Nessuna funzionalità candidata nella matrice reuse-first è approvata automaticamente.

## Leggere prima di lavorare

1. [README](README.md) — installazione, configurazione e uso.
2. [STATUS](docs/STATUS.md) — stato verificato, blocchi e limiti.
3. [ARCHITECTURE](docs/ARCHITECTURE.md) — componenti e confini.
4. [ROADMAP](docs/ROADMAP.md) — sequenza dei gate.
5. [Matrice reuse-first](docs/research/REUSE-ASSESSMENT.md) — aree R-01…R-18 e decisioni di prodotto.
6. [Indice ADR](docs/decisions/README.md).
7. [Componenti di terzi](THIRD_PARTY_NOTICES.md).
8. [AppIcon](docs/design/APPICON-INTEGRATION.md) e [ADR-0003](docs/decisions/ADR-0003-public-release-choices.md) per le decisioni sugli asset e sulla pubblicazione.

## Strategia di verifica (decisione corrente, 2026-11-19)

- **Test prima di review:** per ogni incremento eseguire controlli mirati e regressioni automatiche pertinenti (unitari, integrazione, contratti simulati e casi d'errore); usare test end-to-end limitati soltanto quando autorizzati. Annotare cosa e' stato realmente verificato e cosa resta `NOT RUN` o `UNAVAILABLE`.
- **Niente revisione indipendente sistematica:** non aprire automaticamente una task di reviewer dopo ogni passaggio, agente o piccola modifica. Preferire la scrittura di un test riproducibile a una review che ne replicherebbe soltanto le verifiche.
- **Review solo quando giustificata:** valutarla eccezionalmente per rischi non copribili adeguatamente con test, contratti esterni ambigui, decisioni architetturali rilevanti, sicurezza/credenziali/privacy, migrazioni o operazioni mutanti difficili da annullare, rilascio o incidenti. Esplicitare il rischio specifico e il valore aggiunto prima di assegnarla; non e' un gate obbligatorio per ogni test read-only.
- **Interruzioni:** un errore del runtime/modello non e' un finding sul codice; non ripetere automaticamente una review interrotta. Segnalare `UNAVAILABLE` per quella revisione e basare il proseguimento su evidenze di test sufficienti o su un controllo mirato dei soli rischi scoperti.
- **Separare le evidenze:** i test offline non attestano l'uso live, un probe read-only non autorizza upload o modifiche, e nessun `PASS` elimina limiti o gate di sicurezza esplicitamente concordati. Gli obblighi storici di review documentati per tranche concluse non diventano una politica generale corrente.

## Regole operative

- Non assumere che il codice o una capacità upstream funzionino: verifica codice, contratti e deployment senza modificare servizi.
- Non leggere, stampare, copiare o versionare segreti, configurazioni locali, registri reali, media o metadati personali.
- Non accedere a Fireshare, Jellyfin, IGDB, SteamGridDB, Ollama o media reali senza un task esplicito e un ambiente autorizzato.
- Non usare asset di provenienza o diritti non verificati. La grafica originale «Clip Stack» e la licenza MIT sono approvate e documentate in ADR-0003 e nella documentazione dell’AppIcon.
- Non creare commit, remote, cambiare visibilità o pubblicare aggiornamenti senza autorizzazione separata. La pubblicazione source-only iniziale è già completata.
- Preservare il lavoro preesistente e i dati dell’utente; non riscrivere la storia o alterare metadati senza un piano autorizzato.
- Distinguere sempre **fatto verificato**, **ipotesi**, **desiderio di prodotto**, **PASS**, **FAIL**, **NOT RUN** e **UNAVAILABLE**.
- Registrare le decisioni importanti in ADR e aggiornare STATUS e ROADMAP; non implementare funzionalità non richieste.
