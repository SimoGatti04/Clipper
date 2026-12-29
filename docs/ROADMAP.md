# Clipper — Roadmap

**Stato decisionale:** perimetro e sequenza di prodotto approvati il 2026-11-09 ([ADR-0004](decisions/ADR-0004-pipeline-first-release.md)); architettura e flussi R1 approvati per stage 0 il 2026-11-18 ([ADR-0005](decisions/ADR-0005-r1-core-and-workflow.md)). Implementazione R1 **avviata per incrementi F1 locali**; non equivale a R1 completo né a validazione live. Lo [STATUS](STATUS.md) distingue le capacità implementate da quelle ancora target. I dossier [R1](research/R1-PIPELINE-COMPONENTS.md) e [F1](research/F1-ACQUISITION-DEEP-DIVE.md) sono evidenze di ricerca; ADR-0005 prevale su proposte precedenti.

## Storia e baseline pubblica

- **C0 — Baseline e sicurezza (P0):** completata per il rilascio source-only.
- **C0-R / M4 — Repository pubblica unificata:** completata e pubblicata; CLI Python, app iOS/iPadOS e documentazione nella monorepo MIT. La decisione di repository unica e pubblicazione source-only resta in [ADR-0002](decisions/ADR-0002-public-unified-repository.md) e [ADR-0003](decisions/ADR-0003-public-release-choices.md).
- **C1–C4 — Ricerca e decisione:** capacità Fireshare/Firesync, OSS esterno, feasibility/UX, quindi decisioni e backlog approvati singolarmente. Restano fasi di ricerca, non autorizzazioni automatiche a implementare; si applica il [reuse-first](decisions/ADR-0001-reuse-first.md) e la [matrice](research/REUSE-ASSESSMENT.md).

## Percorso prodotto approvato verso R1

**Checkpoint F1 (2026-11-19):** prima ricognizione osservativa Fireshare chiusa e confermata con `r1 reconcile-progress` sul journal SQLite v7: **392/392 gruppi video locali eleggibili osservati**, **305 corrispondenze candidate**, **87 assenze osservate**, **0 indeterminati**. Questo non completa F1 nel suo complesso: mancano verifica delle corrispondenze remote, gate capacità/formati/privacy e il percorso di import storico autorizzato. I gate post-ricognizione G0–G5, ancora in preparazione, sono descritti nel [piano F1](operations/F1-POST-RECONCILIATION-GATES.md); nessun POST/upload o nuovo servizio approvato da questo aggiornamento.

**Incremento G0 (2026-11-19):** `r1 reconcile-audit` **implementato e PASS offline** (aggregazione per formato video locale, SHA-256 distinto, categoria `mixed`, ultimo esito per endpoint, sola lettura SQLite v7, niente rete/media/token). **Comando successivamente eseguito sul journal reale owner con PASS:** 341 MP4 (305 candidate, 36 assenze); 51 MOV (0 candidate, 51 assenze); mixed=0. Il prossimo gate separato e' la lettura GET-only delle capability effettive del server e la verifica amministrativa della privacy. Nessun upload approvato.

**G2-A (2026-11-19; stato corrente):** correlatore metadata tra gruppi assenti nel journal v7 e catalogo Fireshare in memoria implementato e verificato **OFFLINE PASS**: `r1 reconcile-correlate` (11 test mirati + 327 test CLI PASS, py_compile/diff-check PASS). **Dry-run owner SQLite-only PASS (2026-11-19)**; confermati **87 gruppi (51 MOV, 36 MP4)** con catalogo `not_fetched`. La prova live autenticata e' stata **successivamente eseguita con PASS** (checkpoint successivo). Live owner condizionato da esito preflight, autenticazione admin (POST login) + 2 GET di verifica/catologo, senza download o modifiche video. Gli esiti non certificano equivalenza integrale o assenza e non autorizzano un upload; G2-B (se necessario) potra' usare controlli mirati dei metadati video, G4 privacy tecnico ancora aperto.

**Checkpoint G2-A LIVE (owner-reported, 2026-11-19; stato live corrente):** catalogo Fireshare letto in sessione admin con `r1 reconcile-correlate --live-read-only --execute`, risultato operativo PASS: **357 record remoti**, `completeness=not_verified`; 87 gruppi locali = **42 possibili match, 7 ambigui, 38 senza candidato, 0 insufficienti**. Nessun upload, download video, scrittura SQLite o verifica integrale di identita'; G2-B (confronto metadati evidence-only) e' stata implementata **OFFLINE PARZIALE** nel checkpoint successivo; la prova reale resta `NOT RUN`; la sonda locale offline e' implementata nei checkpoint successivi. G3/G4 e autorizzazione upload restano separati.

**G2-B (2026-11-19; stato corrente):** comparator metadata evidence-only, bridge locale `ffprobe` e CLI one-item/batch bounded implementati e **OFFLINE PASS** (29 test correlazione + 19 bridge, suite totale 364 PASS). Batch con `--probe-local-start-index N`, `--probe-local-max-items K` (1–5, default 3), `--allow-local-media-read --live-read-only --execute`, una sessione admin e un GET catalogo, un file alla volta con controlli volume/fingerprint, deadline 180 s, output sanificato e stop al primo errore. **LIVE owner PASS:** indice 0 one-item e batch START=1, K=3 (3/3 successi); 4 dei 49 gruppi G2-A possibili/ambigui esaminati, tutti `metadata_consistent` con un candidato e segnali durata/risoluzione/codec compatibili; **45 ancora senza confronto locale**. G2-A resta 42 possibili / 7 ambigui / 38 senza candidato, catalogo 357 record non attestato completo. Nessuna equivalenza integrale, privacy o assenza provata; niente skip/upload. G4 e G5 restano gate autonomi; successive letture reali richiedono nuova autorizzazione.

**G1 capability reale PASS (owner-reported, 2026-11-19):** interrogazione GET token-only di `https://clip.simogatti.it` ha confermato `m4v,mov,mp4,webm` come estensioni video supportate, incluse le 51 MOV e le 341 MP4 dell'inventario; non richiede una conversione MOV→MP4 per la sola estensione. Da verificare separatamente codec/player, eventuali equivalenti convertiti e privacy effettiva. Upload non autorizzato.

### F1 — Acquisizione affidabile

Implementare il Core locale one-shot descritto in ADR-0005 per acquisizione affidabile da SSD; NAS e altre sorgenti sono estensioni future da verificare. Il Mac mini legge direttamente dall’SSD, che resta collegato durante il lavoro. Criteri di accettazione di prodotto e flussi sono fissati in ADR-0005: indisponibilità/mancato mount non è cancellazione; al ritorno il lavoro riprende senza perdita silenziosa; originali e destinazioni non sono eliminati automaticamente.

### F2 — Organizzazione e riconoscimento

Dopo la F1, affrontare organizzazione automatica delle clip e riconoscimento del gioco usando, ove disponibili, nome file, video, screenshot e altri indizi. L'obiettivo di prodotto include titoli/date e associazione al gioco in Fireshare, con correzioni manuali e gestione esplicita dei casi incerti. Modelli, fonti, soglie, metadati supportati e flusso di revisione restano **OPEN**.

### UX/control opzionale e confine R1

Per R1 è approvata la CLI come interfaccia del Core in-process (ADR-0005); nessun daemon/backend/container è previsto. Forme client per altri dispositivi non sono selezionate. **R1** è il primo rilascio del percorso quando F1 e F2 soddisfano i criteri concordati e sono verificate insieme. F1/F2 e R1 sono obiettivi approvati; gli incrementi F1 locali sono iniziati, mentre F2 e il rilascio R1 restano da completare e verificare.

### Dopo R1

Dopo il rilascio R1, il lavoro sull'app iOS che comunica con il servizio rilasciato e l'esplorazione di funzionalità avanzate possono procedere in parallelo. Ogni funzionalità avanzata richiede discussione e approvazione del proprietario prima dell'avvio. iOS non è nel percorso pre-R1.

## Sequenza di ricerca

1. In C1–C3, verificare contratti upstream e alternative OSS, licenze, limiti, condizioni operative e UX; consultare il [dossier R1](research/R1-PIPELINE-COMPONENTS.md). **F1 — ricerca tecnica documentale eseguita il 2026-11-09**, con fonti e gap in [F1 Acquisizione — Deep Dive](research/F1-ACQUISITION-DEEP-DIVE.md) e approfondimento della [fattibilità Firesync/macOS](research/F1-FIRESYNC-MACOS-FEASIBILITY.md). Le evidenze e proposte dei dossier restano consultabili, subordinate all’architettura stage 0 approvata; i PoC e le prove su sorgenti reali non sono eseguiti né autorizzati da questo aggiornamento. F2 segue.
2. Confrontare opzioni e PoC mirati solo dopo aver definito con il proprietario le domande prodotto e senza accedere a servizi o dati reali non autorizzati.
3. In C4, registrare in ADR le scelte approvate e separare backlog autorizzato da possibilità esplorative. Il reuse-first resta vincolante.

**Architettura e requisiti funzionali stage 0:** ADR-0005. **OPEN:** comportamento di eventuali backfill aggiuntivi dopo la configurazione, componenti per estensioni future e dettagli quantitativi/distributivi. Lo scratch per remux è ammesso solo quando necessario, con limiti configurabili e pulizia; i dettagli implementativi seguono ADR-0005. Nessuna cancellazione automatica degli originali; import storico o baseline selezionabile per sorgente; niente copie preventive integrali; nessun agente distribuito iniziale. Firesync non è selezionato e il server Fireshare non viene modificato da questa decisione.
