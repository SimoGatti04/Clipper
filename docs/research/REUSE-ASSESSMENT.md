# Clipper — Piano di ricerca approfondita e matrice build-vs-reuse

- **Stato:** ricerca reuse-first in corso. **F1** ha una prima ricognizione documentale approfondita (2026-11-09), senza PoC o selezione; F2 e le altre aree non sono state ancora analizzate in modo equivalente. Vedi [dossier F1](F1-ACQUISITION-DEEP-DIVE.md).
- **Avvio del piano:** 2026-10-28
- **Decisione sovraordinata:** [ADR-0001 — Reuse-first](../decisions/ADR-0001-reuse-first.md)
- **Ambito:** CLI Python, app iOS, Fireshare live, progetti ufficiali collegati, software OSS gratuito esterno
- **Obiettivo:** decidere, funzione per funzione, **se serve**, **come deve funzionare**, **cosa riusare/sostituire/adattare** e **cosa resta da sviluppare**.

> Questa è una **mappa di indagine**, non una lista di feature approvate. I candidati elencati non sono ancora dipendenze selezionate. Le osservazioni CURRENT derivano da una prima lettura statica del progetto, non da test end-to-end; la disponibilità delle capacità upstream deve essere ricontrollata sulle versioni effettive.

## 1. Regole della ricerca

Per ogni funzione:

1. **Comprendere il sistema attuale:** esistenza del codice, scopo, dati posseduti, API, UX, errori, test e debito. Distinguere implementazione presente e comportamento funzionante.
2. **Chiarire il bisogno:** l'utente desidera davvero la funzione? Il comportamento previsto è già quello desiderato o serve un'esperienza diversa? Non considerare l'implementazione legacy come un requisito immutabile.
3. **Cercare ciò che è pronto:** Clipper/workspace → Fireshare → progetti ufficiali (es. Firesync) → OSS gratuito e mantenuto → API/standard/librerie → custom solo se necessario.
4. **Verificare fatti correnti:** versione e commit, compatibilità reale con installazione e piattaforme, route e payload, permessi, licenza, manutenzione, problemi noti, dipendenze, formati, risorse, test e limiti.
5. **Eseguire PoC mirati** quando un'ipotesi critica non è dimostrata, includendo errori e casi avversi. Non modificare il server live, dati o configurazioni senza un piano separato e autorizzazione appropriata.
6. **Raccomandare e sottoporre al proprietario** le scelte di prodotto/UX rilevanti e i compromessi. Evitare di chiedere l'approvazione per meri dettagli tecnici senza impatto.
7. **Registrare esito, evidenze e impatto sul codice:** adottare una capacità nativa, integrare, adattare, sostituire il legacy, mantenere custom, rinviare oppure scartare.

### Vocabolario obbligatorio

**Stato della capacità:** CURRENT / PLANNED / EXPERIMENTAL / DEFERRED / DEPRECATED.

**Stato dell'analisi:** NOT STARTED / DISCOVERY / VERIFIED SOURCE / POC / PROPOSED / OWNER DECIDED / IMPLEMENTED / VALIDATED.

**Qualità dell'evidenza:** CODE INSPECTED (esistenza statica), UPSTREAM DOCS (documentazione corrente), SOURCE VERIFIED (codice/versione esatta), CONTRACT TESTED (test contro API compatibile), LIVE VERIFIED (istanza realmente installata), USER DECIDED (requisito/UX approvato). Non confondere queste etichette.

**Esito di scelta:** REUSE (diretto), ADAPT (config/wrapper/estensione limitata), REPLACE (eliminare/sostituire legacy), CUSTOM (solo delta specifico), DEFER, DROP.

**Fatto vs ipotesi:** marcare KNOWN, INFERRED, ASSUMED, UNKNOWN. Un'affermazione upstream non prova la disponibilità nel deployment effettivo.

## 2. Prima baseline: cose da verificare prima di scegliere

**P0 — compatibilità e integrità**

- **Versione reale di Fireshare:** identificare immagine/digest e versione dell'istanza, schema/migrazioni, configurazione e feature realmente esposte; non inferire la versione da un tag `latest` nel manifest. Confrontare con branch e release ufficiali.
- **Endpoint effettivo:** chiarire il rapporto tra configurazione Clipper e routing dell'infrastruttura; testare DNS/TLS/autenticazione e permessi soltanto in modo autorizzato e non distruttivo.
- **Contratto video_id:** il client Python legacy usa `xxh64` dei primi 16 MiB; verificare l'algoritmo della versione servita e i nuovi contratti, evitando supposizioni durante dedup/reconciliation.
- **Esiti upload:** distinguere trasferimento HTTP, indicizzazione server, registrazione metadata, gioco/tag, dedup e conferma finale; non marcare successo dove è avvenuto un fallimento parziale.
- **Inventario dati storici:** confrontare il registro `processed.json` con contenuti server senza correggere o cancellare automaticamente; il registro locale non dimostra da solo la presenza su Fireshare.
- **Credenziali e dati:** la configurazione locale contiene segreti in chiaro. Durante ricerca/documentazione non copiarli, mostrarli o registrarli nei report; pianificare la separazione del materiale sensibile prima di versionare sorgenti.
- **Perimetro Git:** [ADR-0002](../decisions/ADR-0002-public-unified-repository.md) approva una repository unica pubblica, preferibilmente riusando la history esistente. La radice di Clipper non mostra un repository Git, mentre `ClipperApp/` ne possiede uno annidato. Prima di pubblicare eseguire audit completo di cronologia, segreti e dati locali, quindi migrazione isolata; nessun `git init`/push implicito.

Questa baseline è un **gate di conoscenza**, non autorizza un upgrade Fireshare né una migrazione dei dati.

## 3. Matrice funzionale di ricerca

Le voci sotto rappresentano la **baseline iniziale al 2026-10-28** (allora tutte NOT STARTED) e definiscono due verifiche distinte: tecnica e scelta di prodotto. **Aggiornamento F1 2026-11-09:** R-01, R-02, R-03, R-04 e R-16 sono in **DISCOVERY / SOURCE VERIFIED** per i contratti e le alternative citati nel [dossier F1](F1-ACQUISITION-DEEP-DIVE.md), ma nessun componente è scelto o testato su SSD/NAS; la prova P0 session-based è separata. Resta **OPEN** la valutazione di prodotto; le altre voci sotto non cambiano stato per implicazione. Ordinamento P0 = sicurezza/correttezza, P1 = flussi principali, P2 = opportunità da confermare.

### A. Acquisizione, preparazione e sincronizzazione

**R-01 | P1 | Ingestione automatica, watcher, NAS e regole per cartella**

- CURRENT: la CLI scandisce input locali e una inbox; occorre verificare il comportamento con directory correnti, mount non disponibili e file ancora in scrittura.
- Candidati da indagare: Firesync (watcher, polling NAS, ledger, retry, regole), funzioni ufficiali Fireshare, componenti OSS per watcher macOS/SMB.
- **Tecnica:** OS supportati e packaging; detection della fine scrittura, riconnessione NAS, cambio percorso, doppioni, sicurezza e ripresa dopo crash; compatibilità macOS reale.
- **Prodotto:** avvio manuale vs continuo? Solo cartella inbox o più sorgenti? Vuoi importare tutti i video o selezionarli prima? Notifiche e controllo pausa?
- Stato: NOT STARTED; scelta: OPEN.

**R-02 | P1 | Formati video, remux/transcode e metadati tecnici**

- CURRENT: moduli `file_manager.py`, `metadata_extractor.py` e FFmpeg; serve verificare le estensioni effettive di upload e i cambi ai flussi audio/video.
- Candidati: FFmpeg/ffprobe, MediaInfo, pipeline Fireshare e altre librerie OSS solo se necessarie.
- **Tecnica:** formati realmente accettati dal server, codec, audio, HDR, date/timezone, rotazione, file corrotti, perdita qualità e coerenza contenitore/estensione.
- **Prodotto:** vogliamo preservazione integrale, normalizzazione di compatibilità o copie ottimizzate? È accettabile transcodificare alcuni file? Mantenere originali?
- Stato: NOT STARTED; scelta: OPEN.

**R-03 | P0 | Upload, token dedicati, chunking, resume e stato asincrono**

- CURRENT: `modules/fireshare_client.py` usa login con sessione e upload chunked legacy, poi aggiorna metadata e gioco.
- Candidati: API di upload token ufficiale Fireshare, Firesync e relativi contratti pubblici; riuso diretto invece di nuovo protocollo custom.
- **Tecnica:** versione supportata, permessi/token, rotazione, endpoint, progress/status, retry, resume, conflitti 409, consistenza tra upload accettato e video indicizzato, failure recovery e downgrade.
- **Prodotto:** indicatore di avanzamento? Caricamenti solo unattended o anche manuali? Che fare sui fallimenti parziali: retry automatico o revisione?
- Stato: NOT STARTED; scelta: OPEN.

**R-04 | P0 | Deduplicazione e storico affidabile**

- CURRENT: `modules/dedup.py` usa log locale, confronto remoto per ID e nomi e residui Jellyfin; il codice va analizzato per errori/false conferme.
- Candidati: verifica esistenza nativa Fireshare, ledger/integrità di Firesync, hash/content fingerprint standard, eventuale reconciliation custom minima.
- **Tecnica:** definizione esatta identità, mismatch algoritmi, MOV remux, collisioni/renaming, deleted/reuploaded, API down, idempotenza, dati storici e consistenza locale-remoto.
- **Prodotto:** deduplicare solo bytes identici o anche clip equivalenti? Se un video è cancellato deliberatamente dal server deve essere ricaricato automaticamente?
- Stato: NOT STARTED; scelta: OPEN.

### B. Organizzazione, giochi e comprensione contenuti

**R-05 | P1 | Titoli, date, descrizioni e metadata editoriali**

- CURRENT: parsing da nome file/metadati e successiva modifica sul server.
- Candidati: metadati e API native Fireshare, ffprobe/MediaInfo, altri estrattori OSS dove servano.
- **Tecnica:** campi supportati, date capture vs upload, sovrascritture, tempi di indicizzazione, priorità tra fonti e rate limit.
- **Prodotto:** quali campi compilare automaticamente, quali lasciare originali e quali confermare manualmente? Nome file vs titolo leggibile?
- Stato: NOT STARTED; scelta: OPEN.

**R-06 | P1 | Identificazione del gioco e correzione errori**

- CURRENT: `modules/game_detector.py` usa convenzioni filename, IGDB e fallback vision sperimentato nella CLI.
- Candidati: API giochi e suggerimenti di Fireshare, IGDB, SteamGridDB, regole per cartella di Firesync, database/metadati pubblici e modelli OSS.
- **Tecnica:** copertura, limiti/termini d'uso, omonimie, precisione, confidence, costo inference, modalità offline, correzioni manuali e no-game vs errore.
- **Prodotto:** assegnazione automatica con soglia? Preferisci una conferma quando incerto? Priorità tra nome cartella, filename, visione e modifica utente?
- Stato: NOT STARTED; scelta: OPEN.

**R-07 | P1 | Catalogo giochi, artwork e associazione ai video**

- CURRENT: `modules/game_fixer.py` e client iOS gestiscono giochi/SteamGridDB; verificare se duplicano comportamenti nativi del server.
- Candidati: game API e gestione artwork/custom games di Fireshare; provider esterni soltanto per vuoti reali.
- **Tecnica:** capacità di ricerca/create/update/link, coerenza degli ID, artwork, permessi, invalidazione e compatibilità delle versioni.
- **Prodotto:** artistica automatica ufficiale vs personalizzabile? Vogliamo poter creare giochi manualmente e correggere tutto da iOS?
- Stato: NOT STARTED; scelta: OPEN.

**R-08 | P1 | Tag, cartelle, regole di ordinamento e ricerca**

- CURRENT: da verificare copertura nella CLI e nell'iOS; non assumere che siano assenti sul server.
- Candidati: API Fireshare per folders/tags/folder rules, Firesync, capacità di ricerca/filtri server.
- **Tecnica:** ownership, schema, import a batch, API di assegnazione, permessi, costi della sincronizzazione e limiti UI.
- **Prodotto:** tag e cartelle servono davvero oltre ai giochi? Tassonomia libera o prefissata? Ricerca per titolo/gioco/tag/data?
- Stato: NOT STARTED; scelta: OPEN.

**R-09 | P2 | AI locale per classificazione, descrizioni, riassunti**

- CURRENT: fallback Ollama in CLI e `test_gemma_vision.py` come esperimento separato; nessuna evidenza di pipeline consolidata di analisi completa del gameplay.
- Candidati: modelli/stack OSS di visione e video, Ollama, classificatori specifici, pipeline open source già complete; non reinventare ciò che è pronto.
- **Tecnica:** valutazione su clip reali, accuratezza per gioco, hallucination, latency/VRAM, privacy, ripetibilità, confidenza, fallback deterministic e manutenzione.
- **Prodotto:** AI solo quando naming fallisce o arricchimento di ogni clip? Vuoi descrizioni/didascalie? Quali errori tolleri?
- Stato: NOT STARTED; scelta: OPEN.

**R-10 | P2 | Riconoscimento momenti salienti, eventi e segmentazione**

- CURRENT: nessuna funzionalità di prodotto dimostrata; l'esperimento vision non prova riconoscimento eventi affidabile.
- Candidati: librerie OSS di video understanding, scene detection, ASR/event detection, modelli specializzati per singolo gioco; anche nessuna implementazione.
- **Tecnica:** dataset rappresentativo, precision/recall degli eventi, timestamp, segmenti falsi, tempo/elaborazione locale, licenze dei modelli e costo.
- **Prodotto:** vuoi cercare clip complete o anche momenti all'interno di un video? Quali giochi/eventi contano? Tag suggeriti o tagli automatici?
- Stato: NOT STARTED; scelta: OPEN.

### C. Esperienza iOS, riproduzione e operazioni

**R-11 | P1 | Navigazione iOS: libreria, giochi, filtri, suggerimenti**

- CURRENT: `ClipperApp/ClipperApp/Views/` e `AppViewModel.swift` contengono griglie, search, sort, video per gioco.
- Candidati: feed/filtri/suggerimenti e video API native Fireshare; librerie iOS OSS solo se riducono codice e complessità.
- **Tecnica:** paginazione, sorting server-side, ricerca per tag/cartella, sincronizzazione e chiamate multiple N+1; prestazioni su librerie grandi.
- **Prodotto:** l'app deve replicare Fireshare o offrire un'esperienza diversa? Viste indispensabili, filtri, ricerca, interazioni rapide?
- Stato: NOT STARTED; scelta: OPEN.

**R-12 | P1 | Player iOS, thumbnail, range requests, HDR e condivisione video**

- CURRENT: `VideoPlayerView.swift`, `VideoResourceLoader.swift` e gestione URL video/thumbnail; è presente un workaround di rete da riesaminare.
- Candidati: streaming/thumbnail/transcoding/serving Fireshare, AVFoundation/AVPlayer, componenti OSS solo per capacità mancanti.
- **Tecnica:** compatibilità HTTP range e cookie, redirect/CDN, TLS, video codec, buffering, HDR tone mapping, offline cache, rischio di leak di cookie, riproduzione reale.
- **Prodotto:** streaming solo online? Download offline? AirPlay, PiP, salvataggio, velocità e sharing sono voluti? Meglio il player nativo?
- Stato: NOT STARTED; scelta: OPEN.

**R-13 | P0 | Identità, sessioni, cache e consistenza tra server/account**

- CURRENT: `FireshareAPI.swift`, `KeychainService.swift` e `GameCache.swift`; verifica richiesta su isolamento per utente/server e cache di assenze.
- Candidati: auth/sessioni native Fireshare, Keychain Apple, cache strutturata locale soltanto dove necessaria; token upload non equivalgono a permessi di lettura.
- **Tecnica:** cookie domains e logout, credential scope, 401/403 vs dati assenti, invalida cache, cambio account/server, offline, revoca e storage sensibile.
- **Prodotto:** gestione di più server/account? Login persistente? Comportamento offline e di re-login?
- Stato: NOT STARTED; scelta: OPEN.

**R-14 | P2 | Editing, ritaglio, share links e funzioni editoriali**

- CURRENT: serve verificare che cosa Fireshare permetta già via web/API e che cosa manca nell'app iOS.
- Candidati: editing/crop/thumbnail/share di Fireshare, servizi iOS nativi, eventuali editor OSS soltanto quando necessari.
- **Tecnica:** autorizzazioni, campi API, media transformations, link privati, rollback e persistenza; evitare copie server-side inutili.
- **Prodotto:** vuoi editing completo da telefono o semplici link e correzioni metadata? Condivisione pubblica/privata e durata dei link?
- Stato: NOT STARTED; scelta: OPEN.

**R-15 | P2 | Integrazione Jellyfin e compatibilità legacy**

- CURRENT: esistono `jellyfin_client.py`, `nfo_generator.py` e comandi storici; utilità attuale non confermata.
- Candidati: API native Fireshare, integrazione Jellyfin mantenuta, rimozione del codice non più usato.
- **Tecnica:** se attiva, contratti, sincronizzazione doppia, NFO, affidabilità, dati e manutenzione; se inattiva, dipendenze e percorsi morti.
- **Prodotto:** Jellyfin fa ancora parte del flusso desiderato oppure Fireshare è l'unica destinazione?
- Stato: NOT STARTED; scelta: OPEN.

**R-16 | P1 | Diagnostica, errori, progress e operatività**

- CURRENT: logging e registro locale presenti; semantica degli errori/fallimenti parziali non ancora validata.
- Candidati: stati API e diagnostica Fireshare, ledger/logica Firesync, librerie di logging standard; evitare nuovo sistema di job non necessario.
- **Tecnica:** retry/backoff, telemetria non sensibile, code/stati persistenti, health, crash recovery, tracciabilità per file, segnali vs falsi successi.
- **Prodotto:** report in CLI, dashboard, notifiche o nessuna UI aggiuntiva? Quanto dettaglio di errore è utile?
- Stato: NOT STARTED; scelta: OPEN.

**R-17 | P0 | Versionamento Fireshare, aggiornamenti e reversibilità**

- CURRENT: deploy gestito fuori da Clipper in infrastruttura, con configurazione che va ricostruita per distinguere manifest e runtime effettivo.
- Candidati: immagini e migrazioni ufficiali Fireshare, configurazione GitOps/infrastruttura esistente, procedure backup/restore/rollout ufficiali.
- **Tecnica:** tag vs digest, DB migration, backup verificato, incompatibilità, API/deprecazioni, rollback reale e regressioni player/upload.
- **Prodotto:** preferenza per aggiornamenti frequenti o più conservativi? Qual è il livello accettabile di interruzione? Nessuna decisione è presupposta.
- Stato: NOT STARTED; scelta: OPEN.

**R-18 | P2 | Ricerca semantica e recupero clip tramite contenuti**

- CURRENT: ricerca iOS testuale e metadati; nessuna indicazione di indice semantico validato.
- Candidati: ricerca nativa Fireshare, FTS/database esistenti, embedding e retrieval OSS solo se la ricerca testuale non basta.
- **Tecnica:** qualità su richieste reali, indici, costi di ricostruzione, privacy, latenza, versioni modelli e consistenza con mutazioni Fireshare.
- **Prodotto:** vuoi cercare per titolo/gioco/tag o con frasi tipo 'quella parata negli ultimi secondi'? Quale valore reale aggiunge?
- Stato: NOT STARTED; scelta: OPEN.

## 4. Priorità e ordine della ricerca

**Fase F0 — Fotografia riproducibile (prima di qualunque modifica al server)**

Output: catalogo moduli e loro responsabilità, versione e contratti del Fireshare installato, stato dati e Git, superficie segreti, fattibilità di verifiche read-only. Classificare cosa è KNOWN vs UNKNOWN. Chiudere almeno le incertezze bloccanti dei temi R-03/R-04/R-13/R-17.

**Fase F1 — Mappatura approfondita Fireshare e Firesync**

Output: matrice capability → endpoint/feature → versione minima → autenticazione/permesso → request/response/stati → ownership → limiti → riferimenti upstream → confronto con legacy Clipper. Coprire upload token e legacy, dedup, metadata, giochi, tags/folders, player, crop, suggestions, amministrazione e regole lato client. Verificare su fonti aggiornate e codice upstream, non solo README.

**Fase F2 — Ricognizione OSS esterna e del workspace**

Output: shortlist ragionata per ciascun bisogno rimasto scoperto (includendo quando opportuno l'opzione 'nessuna libreria'); per i candidati raccogliere repository ufficiale, versione/commit, piattaforme, licenza, dipendenze, manutenzione e prove di comportamento. Preferire componenti mantenuti, ma distinguere software maturo e stabile da abbandonato. Nessuna copia di codice prima della verifica licenze.

**Fase F3 — Verifiche di fattibilità**

Output: test/PoC ristretti per i soli punti che cambiano la scelta: hashing/duplicate handling, chunk resume, file parziali e montaggi NAS, gioco e metadata, player iOS, coerenza cache, qualità dei modelli vision. Test rappresentativi, esiti FEASIBLE / FEASIBLE WITH CONSTRAINTS / NOT YET DEMONSTRATED / NOT FEASIBLE. Per verifiche live usare credenziali minime, separare read-only da effetti e non toccare produzione senza autorizzazione.

**Fase F4 — Revisione di prodotto con il proprietario**

Output: per ogni R-xx, domanda 'serve davvero?', proposta di comportamento, confronto con comportamento già pronto, differenze necessarie e costo delle alternative. Riunire le decisioni in gruppi sensati, non in decine di microdomande. Le preferenze non espresse restano OPEN.

**Fase F5 — Scelte e roadmap eseguibile**

Output: decisioni REUSE/ADAPT/REPLACE/CUSTOM/DEFER/DROP motivate, architettura target, code retirement, migrazione e rollback, dipendenze approvate, backlog con gate/verifiche e ADR aggiuntivi solo per scelte importanti. Soltanto dopo avviare implementazioni incrementali.

## 5. Scheda standard per ogni candidato/decisione

Usare la seguente traccia, copiandola in un dossier per ciascuna area solo quando parte la ricerca, per evitare documenti vuoti:

- **ID / funzione / scopo / priorità / stato / revisore / data ricerca**
- **Comportamento CURRENT e evidenza:** file/commit, API testate, dati, problemi noti, fonti e limiti.
- **Requisito desiderato:** user story minima, esperienza corrente vs desiderata, criteri di accettazione, non-goal; approvazione utente: YES/NO/OPEN.
- **Candidati competitivi:** nativo Fireshare, companion ufficiale, OSS, codice locale, soluzione custom; includere anche 'non fare nulla'.
- **Per ciascun candidato:** link ufficiale, licenza e implicazioni concrete, release/commit, supporto OS, API/contratti, error modes, qualità, sicurezza, risorse, privacy, aggiornamenti, compatibilità installazione, costo/beneficio.
- **Evidenze:** cosa letto nel codice/documenti, cosa provato, data e versione, esiti PASS/FAIL/NOT RUN; benchmark solo se cambia la decisione.
- **Differenza residua:** cosa manca rispetto alla UX desiderata e dove può vivere senza duplicare ownership.
- **Decisione motivata:** REUSE/ADAPT/REPLACE/CUSTOM/DEFER/DROP; codice eliminabile, piano migrazione, rollback e rischi; stato OWNER DECIDED solo dopo conferma.

## 6. Punti di partenza da confermare (non ancora conclusioni)

- [Fireshare — repository ufficiale](https://github.com/fireshare-app/fireshare)
- [Fireshare — release ufficiali](https://github.com/fireshare-app/fireshare/releases)
- [Fireshare — documentazione upload token](https://github.com/fireshare-app/fireshare/blob/main/docs/UploadTokens.md)
- [Firesync — repository ufficiale](https://github.com/fireshare-app/firesync)
- [Firesync — release ufficiali](https://github.com/fireshare-app/firesync/releases)
- Stack già presente/da valutare: FFmpeg, MediaInfo, Ollama, IGDB, SteamGridDB, SwiftData/Keychain, AVFoundation. I singoli strumenti possono essere corretti da mantenere, da sostituire oppure superflui in una pipeline semplificata.
- Proprietà di deployment: la documentazione della Fireshare installata è mantenuta in un'area infrastrutturale privata dell'owner; verificare senza alterare il servizio.

## 7. Cosa NON è approvato da questo piano

- Upgrade/riconfigurazione di Fireshare o migrazione dello schema DB.
- Installazione di nuove dipendenze, clonazione/fork di repository o vendoring di codice.
- Ristrutturazione Git, pubblicazione dei sorgenti o caricamento di configurazioni contenenti segreti.
- Refactor o rimozione di moduli, modifiche al comportamento dell'app iOS, creazione di nuove feature.
- Trattare le feature più recenti di Fireshare come già presenti nel deployment.
- Presentare un PoC o un test mock come conferma del comportamento live.

## 8. Criterio di uscita della ricerca

La fase di discovery è sufficiente quando, **per ogni funzione ritenuta utile**, possiamo rispondere con evidenze:

1. Cosa fa oggi Clipper e quanto è affidabile?
2. Cosa offrono davvero Fireshare e i progetti collegati nella versione utilizzabile?
3. Quali alternative pubbliche gratuite sono realistiche e con che licenza/costo?
4. Il comportamento offerto è quello desiderato dall'utente?
5. Che cosa riutilizziamo subito, cosa adattiamo/sostituiamo, cosa sviluppiamo soltanto noi e cosa non implementiamo?
6. Come testeremo, aggiorneremo e, se necessario, torneremo indietro?

Se queste risposte sono incomplete, lo stato rimane OPEN/NOT DEMONSTRATED, non 'deciso'.

---

*Documento di pianificazione creato il 2026-10-28. Da aggiornare man mano che si raccolgono prove e decisioni; non sostituisce i dossier futuri e non certifica alcuna integrazione.*
