# R1 — Ricerca iniziale delle componenti pipeline

**Autorità aggiornata (2026-11-18):** l’architettura e i flussi R1 approvati sono in [ADR-0005](../decisions/ADR-0005-r1-core-and-workflow.md). Le alternative A/B/C, le tabelle di candidati e le voci OPEN di questo dossier sono fotografia della ricerca del 2026-11-09; restano utili come evidenza, ma sono superate dove divergono dall’ADR.

**Stato:** dossier esplorativo di evidenze, non valutazione conclusa di tutti i componenti. Le affermazioni `VERIFIED_SOURCE` riassumono documentazione ufficiale collegata; non attestano comportamento di deployment installati né compatibilità col caso Clipper. `PROPOSED` e `OPEN` riflettono la ricerca del 2026-11-09 e sono subordinati all’[ADR-0005](../decisions/ADR-0005-r1-core-and-workflow.md), che seleziona il disegno di base R1 stage 0. Vedi anche [ADR-0004](../decisions/ADR-0004-pipeline-first-release.md).

**Ricerca F1 estesa (2026-11-09):** [F1 — acquisizione automatica, analisi tecnica approfondita](F1-ACQUISITION-DEEP-DIVE.md) e [Firesync — fattibilità del porting macOS e gap funzionali](F1-FIRESYNC-MACOS-FEASIBILITY.md). Il dossier confronta Fireshare 1.9.0, Firesync, watcher compatibili con macOS, launchd, rclone, Syncthing, vincoli SSD Xbox e comportamento locale di Clipper; distingue SOURCE VERIFIED, LOCAL CODE INSPECTED, OPEN e test NOT RUN. È un approfondimento documentale, **non** una selezione tecnica né un PoC.

## Evidenze upstream — VERIFIED_SOURCE

| Soggetto | Evidenza documentata | Confine / implicazione da verificare |
|---|---|---|
| Fireshare release | [Releases](https://github.com/fireshare-app/fireshare/releases): v1.9.0 indicata come release più recente verificata il 2026-11-09 (12 ottobre 2026), con custom games e HDR; v1.8.3 annuncia upload token e Firesync. | Le note release non provano disponibilità né configurazione nel deployment Clipper. |
| Fireshare upload token (tag v1.9.0) | [UploadTokens.md](https://github.com/fireshare-app/fireshare/blob/v1.9.0/docs/UploadTokens.md): endpoint POST `/api/upload/token` e `/chunked` con bearer token; 201 indica memorizzato/in scansione, non indicizzato; 409 duplicato. I gruppi chunk sopravvivono al riavvio ma scadono dopo un giorno. `exists?video_id=...` usa XXH3_128 dei primi 16 MiB. `/options` espone giochi/cartelle/tag/folder rules; gioco sconosciuto rifiutato con 400. Campi documentati: `file,title,folder,game_id,game,tag_ids`; `recorded_at` non è elencato. | P0 ha verificato il percorso session legacy, non token. Supporto e semantica di data/metadati sono gap da chiarire prima di una migrazione; non inferire che `recorded_at` sia supportato. |
| Firesync | [README main](https://github.com/fireshare-app/firesync/blob/main/README.md): distribuzione dichiarata Windows/Linux, non macOS ufficiale; app companion Tauri/Rust, watcher/coda/ledger SQLite, stabilizzazione file e upload chunked riprendibile. Include recupero per mount disabilitati, polling di network drive, regole cartella e attesa per giochi non associati; file preesistenti al collegamento cartella sono saltati nella baseline salvo import manuale. [Ledger](https://github.com/fireshare-app/firesync/blob/main/src-tauri/src/ledger/mod.rs); [watcher](https://github.com/fireshare-app/firesync/blob/main/src-tauri/src/watcher/mod.rs). | Repo dichiara GPLv3. Compatibilità macOS senza lavoro, comportamento con mount path variabile e idoneità come prodotto separato/API restano da verificare. Non importare codice GPL in Clipper senza valutazione specifica. `main` è mobile: riconfermare versione e licenza prima di decisioni. Nessun impegno a usarlo. |
| rclone | [copy](https://rclone.org/commands/rclone_copy/): copia incrementale senza cancellare destinazioni; [sync](https://rclone.org/commands/rclone_sync/): rende la destinazione uguale alla sorgente e può cancellare file. | Trasferimento file non equivale a metadata/API Fireshare; `sync` per sorgenti assenti è rischio, non soluzione proposta. |
| Syncthing | [FAQ ufficiali](https://docs.syncthing.net/users/faq): marker `.stfolder` partecipa ai controlli di presenza e sincronizzazione; modello replica modifiche tra dispositivi. | Non assumere che replica sia intake sicuro: cancellazioni/conflitti richiedono analisi di policy e recovery. |
| watchdog polling | [PollingObserver](https://python-watchdog.readthedocs.io/en/stable/api/observers_polling.html): documenta `DirDeletedEvent` e arresto del watcher quando la directory monitorata non esiste (per i casi indicati nella documentazione). | Occorre verificare comportamento della versione scelta e strategia di riattacco dopo mount; non basta un watcher. |
| Apple launchd | [launchd.plist man page](https://github.com/apple-oss-distributions/launchd/blob/main/man/launchd.plist.5): `StartOnMount` è un possibile trigger di avvio. | Non è da solo una garanzia di scansione, coda o recupero; verificare semantica e adeguatezza. |

## Topologia iniziale e sorgenti future — USER DECIDED 2026-11-09

- **Attuale, USER CONFIRMED:** Xbox è la sorgente di cattura. Percorsi osservati: Xbox → download al Mac mini → SSD; oppure Xbox → SSD collegato a Xbox → scollegamento → collegamento dell’SSD al Mac mini. L’SSD è la destinazione locale finale e il Mac mini l’attuale punto di elaborazione/accesso.
- **Decisione per l’ingest iniziale:** il Mac mini lavora leggendo direttamente dall’SSD, che resta collegato per tutta la lavorazione. Non si fanno copie preventive integrali degli originali sul disco interno per sopravvivere allo scollegamento. Se il disco si stacca, la lavorazione si sospende/resta pending e riprende alla riapparizione; ingest automatico non significa autonomia durante la disconnessione, e questa sospensione è accettata.
- **Stato/duplicati/sicurezza:** persistenza dello stato, riconciliazione e nessuna cancellazione automatica sono obiettivi del comportamento da rendere verificabili; assenza del volume non equivale a cancellazione del contenuto. Check di file stabile prima della lettura e prevenzione dei trasferimenti duplicati sono **PROPOSED**, non soluzioni tecniche decise.
- **Nessun agente residente/distribuito richiesto nella prima release:** il nodo iniziale è il Mac mini. In futuro, dispositivi potranno usare un client messo a disposizione come parte della soluzione per selezionare una sorgente e caricare clip al server. Non è detto che sia sviluppato da zero: valutare prima riuso di client OSS/ufficiale, poi adattamento/wrapper, e custom solo se manca un’alternativa. Scelta e topologia (Fireshare diretto vs intermediario Clipper) dipendono dalla ricerca e dalle fasi precedenti; restano aperti protocollo, SDK, sistemi operativi e forma (CLI/dashboard/app). Nessun client distribuito è richiesto nell’ingest iniziale Mac mini.
- **Futuro, non confermato oggi:** NAS e altre sorgenti sono casi di estensione richiesti dalla roadmap, non fonti attualmente usate confermate.
- La preferenza è evitare staging preventivo dell’intero originale; non promette assenza assoluta di file temporanei. Eventuali output necessari a remux/transcode vanno identificati e discussi.

Non si inferiscono frequenza, formato, volume o filesystem, numero di SSD/Xbox, posizione della copia originale o grado di automazione dei trasferimenti.

### Modalità di import per sorgente — USER DECIDED

Alla configurazione di ciascuna sorgente, l’utente può scegliere esplicitamente tra:

1. importare anche le clip storiche già presenti, con verifica e deduplica remota per evitare duplicati; oppure
2. creare una baseline senza importare l’esistente e acquisire solo file nuovi osservati dopo l’attivazione.

La modalità è scelta per sorgente, senza default o interfaccia prestabiliti. Accettazione proposta: baseline e storico non devono causare eliminazioni automatiche; sorgente non montata ≠ file cancellato; un journal persistente e riconciliazione/deduplica devono consentire resume senza duplicazioni. Il comportamento per cambio successivo di modalità o backfill aggiuntivo resta OPEN.

## Alternative esaminate nella ricerca 2026-11-09 — non prevalgono su ADR-0005

| Candidato | Possibile ruolo | Da verificare / rischio | Stato |
|---|---|---|---|
| Fireshare nativo | Riutilizzare API, token, opzioni e dedup/index già offerti. | Contratto token vs sessione, indicizzazione asincrona, metadati/data, permessi, versione effettivamente installata. | PROPOSED; nessuna scelta |
| Firesync | Valutare companion esistente per watcher e coda verso Fireshare. | GPLv3, assenza distribuzione macOS ufficiale, backfill, mount path e integrazione/controllo. | PROPOSED; OPEN |
| Clipper-specifico | Colmare solo gap dimostrati con un servizio/worker o orchestrazione propria. | Rischio duplicazione e manutenzione; delimitare API, responsabilità e licenze. | PROPOSED; OPEN |
| rclone | Possibile trasporto/copia per fonti compatibili. | `copy` non gestisce metadata Fireshare; evitare semantica distruttiva di `sync` con sorgenti intermittenti. | PROPOSED; OPEN |
| Syncthing | Possibile trasporto/replica tra dispositivi. | Non coincide necessariamente con ingestion; propagazione di delete/conflitti e ownership. | PROPOSED; OPEN |
| watchdog / launchd | Primitive di osservazione/attivazione su host Apple. | Non costituiscono da sole coda durevole o recovery; mount/network edge cases. | PROPOSED; OPEN |

## Varianti archiviate della ricerca pre-stage-0 — superate per l’architettura iniziale

- **A — Hub:** Mac centrale controlla mount condivisi e rimovibili.
- **B — Companion alle sorgenti:** client lato dispositivo invia a un intake centralizzato.
- **C — Ibrida:** combinazione di hub e companion, da giustificare con requisiti e complessità.

## Qualità da investigare — PROPOSED, non specifiche approvate

- Sorgente assente/non montata ≠ file eliminato; nessuna eliminazione automatica di originali o destinazioni.
- Rilevare file stabili prima dell'acquisizione; coda durevole a riavvio e durante offline.
- Identità contenuto e riconciliazione remota esplicite, senza presumere equivalenza tra hash.
- Permessi minimi, retry/recovery osservabili e nessuna perdita silenziosa.

## Sequenza di ricerca proposta

**F1 prima:** inventario delle sorgenti e dei vincoli; confronto dei modelli; chiarimento dei contratti Fireshare; PoC eseguibile solo su fixture/sorgenti rappresentative NAS e SSD, con casi offline/reattach e senza cancellazioni. Il PoC richiede una domanda e un ambiente approvati; non è autorizzato da questo dossier.

**F2 dopo:** ricerca multi-evidenza per gioco/titolo/data, verifica dei metadati effettivamente accettati, trattamento di bassa confidenza tramite revisione manuale/hold. Non scegliere modelli o soglie prima di confrontare accuratezza, costi e privacy.

## Domande prodotto aperte

1. Come deve essere gestito un cambio successivo della modalità di import o un backfill aggiuntivo per una sorgente già configurata?
2. Eventuali output di remux/transcode richiedono spazio temporaneo locale, e quali limiti vanno concordati?

## Fonti e limiti

Le fonti sono documentazione upstream ufficiale collegata in tabella, consultata per esplorazione documentale. Le pagine `main` possono cambiare; i dettagli sono ipotesi documentate finché non si fissa una versione. Non sono stati testati servizi reali, deployment Clipper, upload, dispositivi o media personali. L'assenza di un campo nella lista dei parametri documentati non prova da sola che l'API lo rifiuti: è un gap contrattuale da verificare con fonte/versione o PoC autorizzata.
