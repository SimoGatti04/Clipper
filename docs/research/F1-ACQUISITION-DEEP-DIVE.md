# Clipper R1 / F1 — Ricerca approfondita sull'acquisizione automatica

**Aggiornamento decisionale (2026-11-18):** questo dossier conserva le evidenze e le valutazioni raccolte il 2026-11-09. Le sue proposte, domande aperte e varianti architetturali sono subordinate all’[ADR-0005](../decisions/ADR-0005-r1-core-and-workflow.md), che registra il disegno R1 approvato per stage 0. I risultati di ricerca non attestano implementazione o prove live.

**Ricognizione:** 9 novembre 2026. **Stato al momento della ricerca:** evidenze documentali e ispezione del codice, non decisione architetturale né autorizzazione all'implementazione. Le aperture sulle componenti sono state successivamente risolte per il disegno base in ADR-0005. **Scopo:** primo rilascio R1, fase F1; la classificazione dei giochi (F2) è trattata solo dove vincola il trasporto.

**Fonti primarie:** tag [Fireshare v1.9.0](https://github.com/fireshare-app/fireshare/releases/tag/v1.9.0), codice e documentazione ufficiali di [Fireshare](https://github.com/fireshare-app/fireshare), repository [Firesync](https://github.com/fireshare-app/firesync) (branch main osservato il 2026-11-09), documenti ufficiali degli altri strumenti, e codice locale di Clipper. Le fonti main possono cambiare; prima di una scelta definitiva fissare un commit o tag. Nessun test su SSD, NAS o produzione è stato eseguito per questo dossier.

## 1. Legenda delle prove

- **USER DECIDED:** scelta di prodotto esplicita, già registrata in [ADR-0004](../decisions/ADR-0004-pipeline-first-release.md).
- **LOCAL CODE INSPECTED:** comportamento identificato leggendo il codice Clipper attuale; non implica test di affidabilità sul dispositivo.
- **SOURCE VERIFIED:** documento o codice upstream della versione indicata; non implica che la capacità sia stata provata sul Mac o nell'istanza configurata.
- **LIVE VERIFIED (P0):** solo lo smoke reale sintetico session-based già registrato in [STATUS](../STATUS.md) e nel [runbook](../operations/FIRESHARE-LIVE-SMOKE.md): upload/indicizzazione/metadati/dedup/cleanup. Non comprende watcher, token upload, riconnessione SSD, NAS né classificazione gioco.
- **OPEN / PROPOSED / NOT RUN:** ipotesi di design, decisioni non ancora prese, test non eseguiti. Le raccomandazioni qui sotto non costituiscono selezione tecnica.

## 2. Perimetro deciso e input reale

**USER DECIDED:** le clip nascono su Xbox. O vengono scaricate al Mac mini e archiviate sull'SSD, oppure l'SSD è collegato prima a Xbox e poi al Mac. Il contenuto originale rimane sull'SSD; mentre Clipper lavora il disco resta collegato. **Niente copie preventive integrali** sul disco interno solo per permettere l'elaborazione dopo lo scollegamento. In caso di assenza dell'SSD è accettabile sospendere e riprendere al ritorno della sorgente. L'assenza di una sorgente non è una cancellazione. Mac mini come nodo iniziale unico, senza agenti distribuiti. Nessuna eliminazione automatica dei file di origine.

**USER DECIDED:** per ogni sorgente, al momento dell'attivazione si deve poter scegliere tra (a) importare anche lo storico, con deduplica, e (b) registrare una baseline di quanto esiste e monitorare soltanto i nuovi file. Non è stato deciso un default; non sono ancora definiti cambi di modalità successivi, backfill successivo o interfaccia di configurazione.

**Futuro:** NAS e dispositivi ulteriori devono essere possibili, ma non sono fonti oggi confermate. Un futuro client per selezionare le sorgenti e caricare video potrà essere **riusato, adattato o sviluppato**: nessuna implementazione proprietaria è obbligatoria. Il client e la topologia server si decideranno dopo la ricerca e in base ai componenti adottati. L'app iOS rimane dopo R1.

**Vincoli ancora sconosciuti:** formato del volume SSD e degli originali, dimensione/media dei file, quantità di clip, disponibilità del disco e frequenza dei collegamenti, stabilità dei nomi/mtime, libreria storica, capacità di upload disponibile, comportamento effettivo del mount e provider di Fireshare. Non ricavare questi dati da supposizioni.

## 3. Baseline locale: che cosa Clipper possiede già

| Capacità | Evidenza nel codice locale | Implicazione |
|---|---|---|
| Elaborazione CLI | [cli/clipper.py](../../cli/clipper.py), funzioni scan_inbox, main e process_clip: scansione una tantum e ciclo su file rilevati. | **Non esiste ancora un servizio di osservazione continuo**, né attach/re-attach o pianificazione per sorgente. |
| Trasferimento Fireshare | [cli/modules/fireshare_client.py](../../cli/modules/fireshare_client.py): login di sessione, upload chunked, verifica indicizzazione e metadati, journal atomico, gestione di partial/recupero. | **P0 già validato** su un file sintetico; mantenere protezioni fail-closed e non introdurre invii paralleli senza analisi. |
| Deduplicazione locale e remota | [cli/modules/dedup.py](../../cli/modules/dedup.py): registro processed.json sotto lock e verifica contro il catalogo remoto. | Riutilizzabile come punto di partenza, ma è da verificare la scala su molte sorgenti, la completezza del catalogo e il recupero da mount assente. |
| MP4 originale | process_clip imposta upload_path = video_path e carica direttamente se l'estensione non è MOV. | Sul percorso normale MP4 **non viene creata una copia preventiva del video** da questa funzione. |
| MOV | process_clip usa remux_to_mp4 su temp_frames, poi carica il file temporaneo e lo elimina nel finally. | **Eccezione reale** al requisito di evitare grandi temporanei. Verificare se Fireshare 1.9.0 possa acquisire il MOV originale senza remux, se codec/player lo consentono. |
| Immagini di analisi | Vision fallback estrae frame in temp_frames, poi li elimina. | Non sono copie integrali del video, ma consumano spazio e I/O: F2 dovrà disporre di un limite. |
| Data | Se i tag non forniscono una data, process_clip usa mtime (data di download/copia possibile). | Non equivale necessariamente alla data di cattura Xbox. Serve un criterio di provenienza in F2, non un'assunzione. |
| Copia locale legacy | [cli/modules/file_manager.py](../../cli/modules/file_manager.py) ha copy_clip_to_library, ma non è invocata dal percorso process_clip esaminato. | Prima di riusare altri comandi legacy verificare che **non creino copie sul Mac** contro i vincoli R1. |

**Non promettere zero file intermedi:** il contratto approvato riguarda il video originale. Output derivati di remux/transcode sono un punto di fattibilità. Per la sorgente SSD, preferire lettura senza modifiche; il registro delle acquisizioni deve rimanere sul Mac, non scritto sul disco della Xbox (vedi sezione 7).

## 4. Fireshare 1.9.0 — funzionalità native da riutilizzare

**SOURCE VERIFIED:** [release v1.9.0](https://github.com/fireshare-app/fireshare/releases/tag/v1.9.0), [UploadTokens.md al tag](https://github.com/fireshare-app/fireshare/blob/v1.9.0/docs/UploadTokens.md), [implementazione upload_tokens.py](https://github.com/fireshare-app/fireshare/blob/v1.9.0/app/server/fireshare/api/upload_tokens.py) e [video.py](https://github.com/fireshare-app/fireshare/blob/v1.9.0/app/server/fireshare/api/video.py).

| Contratto | Evidenza e limiti |
|---|---|
| Token | Token dedicato per utente, revocabile, limitato all'upload. GET /api/upload/token ne verifica la validità. Non è una sessione completa per modificare altri metadati. |
| Upload singolo | POST /api/upload/token; video e immagini. Formati video documentati: mp4, m4v, mov, webm; immagini: jpg, jpeg, png, webp, gif. **La disponibilità di MOV nell'API è un motivo concreto per testare la rimozione del remux locale, non prova da sola compatibilità codec/player.** |
| Upload chunked | POST /api/upload/token/chunked. Risposta 202 per chunk incompleti, 201 quando l'asset assemblato è salvato e la scansione avviata. Il set di chunk può sopravvivere a restart, ma gli incompleti possono essere rimossi dopo circa un giorno: resume richiede stato locale e riconciliazione. |
| Dedup prima dei byte | GET /api/upload/token/exists?video_id=...; ID xxh3_128 dei primi 16 MiB. Evita un trasferimento già presente; 409 resta un possibile esito duplicato dell'upload. Il confronto del prefisso non dimostra identità crittografica totale: usare comunque il contratto server e le verifiche di stato. |
| Opzioni native | GET /api/upload/token/options: cartelle, giochi, tag, folder rules. Il nome di un gioco non presente è rifiutato con 400; non crea giochi in automatico. |
| Metadati in upload | Form documentato e letto dal codice server: title, folder, game_id/game, tag_ids. **recorded_at non è letto in _prepare_upload/_parse_upload_metadata**; non assumere che il token lo salvi. Il flusso legacy di Clipper esegue invece un PUT separato su /api/video/details/ID tramite sessione. |
| Stato finale | **201 = accettato, non finalizzato/indicizzato**. L'esito completo deve usare GET/readback e verifiche, come P0; senza queste non marcare la coda done. |
| Proprietà dei dati | Il server possiede libreria, giochi, tag e scansione. Evitare un secondo database remoto delle stesse informazioni in Clipper; persistere soltanto lo stato di orchestrazione necessario. |

**Nota sull'estrazione data lato server:** lo scanner Fireshare v1.9.0 assegna già Video.recorded_at tramite util.extract_date_from_file, che cerca tag ffprobe, data nel nome file e infine mtime del file ricevuto. Pertanto la mancanza di recorded_at nel form token **non implica che ogni data sia persa**, ma nei file senza tag/nome utili il fallback potrebbe diventare la data dell'upload. Anche timezone/precisione vanno verificate. Fonte: [scanner](https://github.com/fireshare-app/fireshare/blob/v1.9.0/app/server/fireshare/cli.py) e [util](https://github.com/fireshare-app/fireshare/blob/v1.9.0/app/server/fireshare/util.py); strategia in [dossier Firesync](F1-FIRESYNC-MACOS-FEASIBILITY.md).

**Punto architetturale critico:** passare dall'upload session-based validato in P0 all'API token (utile per client futuri) **non è una sostituzione meccanica**. Il token da solo non dispone dell'API PUT dettagli dell'utente e non gestisce recorded_at nel contratto di upload osservato. Occorre una proposta esplicita di conservazione data: proseguire con la sessione per il nodo locale, separare upload da arricchimento con credenziali appropriate, oppure verificare e discutere eventuale ampliamento API upstream. **OPEN**, senza modifiche al server.

**Altro gate aperto:** P0 non risolve l'ambiguità di un journal pending con GET details 404, né dimostra completezza/paginazione del catalogo. La policy di recovery non deve trasformare un esito incerto in un secondo POST automatico.

## 5. Firesync — valutazione del riuso reale

**Approfondimento successivo, 2026-11-09:** [Fattibilità del porting macOS e funzioni mancanti](F1-FIRESYNC-MACOS-FEASIBILITY.md). Il checkout ufficiale Firesync 1.2.0 è stato fissato al commit 0285236e357090364d1ded0cfe99c232b9e4529e; sul Mac mini la toolchain è presente, ma il cargo check offline non può concludersi perché manca la crate chrono in cache. La ricerca individua anche due delta critici di integrità: done su HTTP 201 senza indicizzazione e possibili retry dopo un esito POST ambiguo. **Il port è plausibile, non ancora dimostrato.**

**SOURCE VERIFIED:** [README ufficiale](https://github.com/fireshare-app/firesync/blob/main/README.md), [Cargo.toml](https://github.com/fireshare-app/firesync/blob/main/src-tauri/Cargo.toml), [Tauri config](https://github.com/fireshare-app/firesync/blob/main/src-tauri/tauri.conf.json), [watcher](https://github.com/fireshare-app/firesync/blob/main/src-tauri/src/watcher/mod.rs), [network](https://github.com/fireshare-app/firesync/blob/main/src-tauri/src/watcher/network.rs), [catchup](https://github.com/fireshare-app/firesync/blob/main/src-tauri/src/watcher/catchup.rs), [settle](https://github.com/fireshare-app/firesync/blob/main/src-tauri/src/watcher/settle.rs), [ledger](https://github.com/fireshare-app/firesync/blob/main/src-tauri/src/ledger/mod.rs), [retry](https://github.com/fireshare-app/firesync/blob/main/src-tauri/src/queue/retry.rs), [upload](https://github.com/fireshare-app/firesync/blob/main/src-tauri/src/api/upload.rs). Codice main osservato il 2026-11-09: serve pin a commit prima di PoC.

**Ciò che offre già**:
- companion Tauri/Rust con watcher, upload token, interfaccia di controllo, upload stream direttamente dal file, speed limit, pausa, notifiche;
- SQLite persistente con stati baseline/queued/uploading/done/duplicate/skipped/failed e chiave (folder_id, path); marker temporali per catch-up;
- controllo di stabilità (dimensione/mtime su più letture; Linux CloseWrite, controllo file non condiviso su Windows); evita l'upload di file evidentemente in crescita, senza garanzia assoluta per pause di scrittura lunghe;
- catch-up dopo interruzioni, mancato mount, restart e pause; folder rules, filtri per formato/dimensione, import manuale di file già presenti; retry con backoff;
- upload chunked, check preliminare di esistenza, resume ove sostenuto dal contratto e riconoscimento di errori permanenti;
- regole dei giochi basate su sottocartelle e opzioni fornite da Fireshare: le sottocartelle non riconosciute attendono intervento, invece di inventare un'associazione.

**Limitazioni specifiche per Clipper, dimostrate da sorgente**:
1. **Non esiste una release macOS ufficiale:** README e target di packaging elencano Windows e Linux, non DMG/macOS. Non dichiarare che il prodotto sia già pronto sul Mac.
2. **Lo sviluppo macOS non equivale al supporto operativo:** in watcher/network.rs il ramo non-Windows/non-Linux restituisce esplicitamente false e commenta che macOS non è una piattaforma distribuita: una build di sviluppo tratterebbe i network drive come dischi locali. È un difetto funzionale concreto per il requisito NAS futuro.
3. **Non è una libreria di ingest headless pronta all'uso:** core è intrecciato con la configurazione, il ledger, i plugin e la UI Tauri. Il riuso come eseguibile/servizio separato o port richiede prova concreta di compilazione, gestione tray, keychain, autostart, mount e packaging.
4. **Data di registrazione:** UploadMeta di Firesync espone folder, game, title e tag_ids, ma non recorded_at; si collega al gap del token upload.
5. **Licenza:** Cargo.toml dichiara GPL-3.0-only. Clipper è MIT. Eseguire un programma GPL separato o interfacciarvisi tramite API non equivale automaticamente a incorporarne codice in Clipper, ma **copia, fork, modifica e ridistribuzione richiedono un'analisi di compatibilità e obblighi della licenza**, prima di scegliere. Non assumere che una traduzione del sorgente rimuova obblighi.
6. **Baseline/catch-up:** i file già presenti quando si aggiunge la cartella sono normalmente mantenuti come baseline; possono essere inviati su scelta. La logica di catch-up usa timestamp e slack di 120s: verificare sui dischi Xbox con mtime conservato o alterato, per non confondere file comparsi durante un'assenza con file vecchi.
7. **Ripresa e concorrenza:** il sistema gestisce file e chunk, ma le promesse README non sostituiscono un test di interruzioni sulla combinazione host SSD/macOS/Fireshare reale.

**Conclusione preliminare:** Firesync è il candidato con la maggiore copertura funzionale nativa, **ma non è un'opzione plug-and-play per il Mac mini**. Confrontare un port GPL mantenibile con il riuso di primitive OSS e del client P0, senza scegliere prima di un PoC e di una valutazione licenze.

## 6. Alternative complementari da confrontare

| Candidato | Fonte e licenza | Impiego realistico | Giudizio preliminare |
|---|---|---|---|
| [watchdog](https://github.com/gorakhargosh/watchdog) | Python, Apache-2.0; [API polling](https://python-watchdog.readthedocs.io/en/stable/api/observers_polling.html) e [macOS](https://python-watchdog.readthedocs.io/en/latest/installation.html). | Eventi nativi FSEvents, polling; occorre manager per mount/restart e scansione all'avvio. Il polling observer può interrompersi quando la root scompare. | **SHORTLIST:** possibile watcher su Mac, non una coda/upload completa. |
| [watchfiles](https://watchfiles.helpmanual.io/) | Python/Rust Notify, MIT; pacchetti macOS ARM64. | Alternativa di watch ad alte prestazioni; integrazione asyncio. Semantica di mount/reattach da testare. | **SHORTLIST:** confronto diretto con watchdog per il caso SSD. |
| [launchd](https://support.apple.com/guide/terminal/script-management-with-launchd-apdc6c1077b-5d5d-4d35-9c19-60f2397b2369/mac) | nativo macOS; [StartOnMount e StartInterval](https://github.com/apple-oss-distributions/launchd/blob/main/man/launchd.plist.5). | Avvio e mantenimento del processo, trigger a mount e scansione periodica. Non stabilisce file completi o coda. | **SHORTLIST:** componente operativo naturale sul Mac, da combinare con scansione idempotente. |
| [rclone copy](https://rclone.org/commands/rclone_copy/) | Strumento di copia. | Utile per trasferimenti file↔file su origini remote in futuro, senza cancellare destinazioni; non invia metadata tramite API Fireshare. [rclone sync](https://rclone.org/commands/rclone_sync/) può cancellare file. | **NON CORE per SSD locale**: richiederebbe copia indesiderata o un'ulteriore pipeline. |
| [Syncthing](https://docs.syncthing.net/users/faq) | Replica tra dispositivi; [licenza MPL-2.0](https://github.com/syncthing/syncthing). | Eventuale distribuzione futura di file da sorgenti remote; .stfolder controlla presenza, ma al ritorno del volume modifiche reali incluse cancellazioni possono propagarsi. | **DEFER per F1 locale**: non sostituisce classificazione/upload Fireshare e introduce semantica di replica. |
| [FileFlows](https://fileflows.com/pricing) | Motore workflow media con piano personal free e limiti commerciali/feature. | Potenziale elaborazione multiformato in F2 o futuro transcoding. | **DEFER**: eccesso di architettura per watcher+uploader SSD; condizioni e capacità delle versioni vanno studiate solo con un bisogno concreto. |
| FFmpeg/ffprobe | Già nello stack Clipper. | Ispezione e eventuale conversione se formati/codec richiedono file derivati. | **REUSE EXISTING**, non introdurre ricodifica di default. |

**Perché non selezionare subito rclone/Syncthing:** lo scopo prioritario è trasferire direttamente l'originale SSD → Fireshare e aggiornare stato remoto. Una sincronizzazione di cartelle aggiungerebbe una copia o una semantica di replica non voluta. Valutarli soprattutto per sorgenti remote future, non come cuore di F1.

## 7. Mac e SSD Xbox: punti che cambiano la fattibilità

1. **Filesystem da verificare senza formattare.** Il formato reale dell'SSD non è noto. [Apple](https://support.apple.com/it-it/101830) documenta che NTFS su macOS può essere leggibile ma non scrivibile. Per Clipper può essere sufficiente **leggere**: il ledger, lo stato, i lock e i file temporanei devono stare su storage locale Mac, non sull'SSD. Non proporre formattazioni né scrittura di marker su un volume Xbox senza necessità.
2. **Identità della sorgente, non solo nome cartella.** Un percorso /Volumes/Qualcosa può essere assente, rinominato o occupato da un altro volume. PROPOSED: associare una sorgente a identità di volume e sottopercorso, verificare il volume effettivo prima di attribuirgli file, non affidarsi solo alla stringa del mount. [Utility Disco Apple](https://support.apple.com/en-az/guide/disk-utility/dskutl1005/mac) espone formato e mount; identificatore stabile disponibile va verificato sul filesystem reale.
3. **Eventi filesystem = segnali, non fonte della verità.** Eventi possono mancare in spegnimento/sospensione/disconnessione; progettare un inventario idempotente e una scansione all'avvio/riattacco, eventualmente periodica. Per NAS usare polling se gli eventi non sono affidabili. La differenza reale fra watchdog e watchfiles è da misurare, non assumere.
4. **File concluso.** Prima dell'upload servono controlli ripetuti di size/mtime e disponibilità del file. Se viene scollegato o modificato durante il trasferimento, distinguere errore di lettura, esito POST incerto e nuovo contenuto; mai usare un successo pregresso per un file cambiato.
5. **Conservazione.** Zero cancellazioni automatiche degli originali, niente rclone sync o policy di trash. L'eventuale cleanup riguarda **solo** prodotti intermedi esplicitamente creati/identificati da Clipper e mai un video sorgente.
6. **Capacità I/O.** La lettura diretta evita doppio consumo disco Mac, ma vincola l'upload alla permanenza della connessione SSD. È un comportamento accettato. Non promettere continuazione dopo disconnessione.

## 8. Confronto delle architetture possibili

| Opzione | Componenti e comportamento | Vantaggi | Blocchi / costi | Stato |
|---|---|---|---|---|
| **A — Clipper Mac hub leggero** | CLI P0 esistente + manager sorgenti/ledger + watcher OSS + launchd + Fireshare. SSD letto direttamente. | Compatibile con il perimetro scelto, riusa P0, evita nuovo servizio server e codice GPL incorporato, trasferimento diretto. | Da costruire logica di mount/rescan, per-sorgente baseline, queue e retry. | **CANDIDATO FORTE, non approvato** |
| **B — Firesync su macOS** | Port/build del companion Tauri e sue correzioni per macOS, eventuale integrazione con arricchimento Clipper. | Molto già pronto (watcher/coda/UI/recovery); codice tray/Keychain/LaunchAgent per macOS già presente. | Nessuna release macOS, path di rete trattati come locali, licenza GPLv3, stato DONE anticipato rispetto a indicizzazione, retry incerto e data token non esplicita. | **Candidato credibile da PoC mirato, non selezionato** |
| **C — Firesync su host Windows/Linux** | Componente esterno che vede l'SSD via share/mount; Clipper rimane per metadata. | Distribuzione Firesync supportata. | Nuova dipendenza operativa, condivisione SSD, doppia ownership dei job, possibile duplicazione o copia extra. | **Non preferita per Mac+SSD iniziale; futura opzionale** |
| **D — rclone/Syncthing come primo stadio** | Trasferisce/replica file a un altro storage prima dell'upload Fireshare. | Utile con sorgenti distribuite. | Copie, conflitti e cancellazioni divergono da vincoli; aggiunge hop e stato. | **RINVIATA per F1 locale** |
| **E — montare SSD direttamente sul server Fireshare** | Fireshare scansiona file di un volume condiviso in luogo dell'API upload. | Potrebbe evitare il POST se storage davvero accessibile al server. | Volume rimovibile, ownership/storage temporaneamente assente, lifecycle server, identità e permessi; non verificata topologia fisica. | **Non selezionabile senza analisi dedicata; non assumere supportata** |

**Valutazione, non decisione:** oggi A è la strada con meno incompatibilità dimostrate; B merita un PoC perché il suo core copre molte funzioni. Il valore del riuso resta centrale: l'obiettivo di A non è riscrivere Fireshare, Firesync o sistemi già pronti, ma riutilizzare P0 e librerie di osservazione/durabilità ove serve.

## 9. Modello di stato proposto (da discutere prima dell'implementazione)

Non è un nuovo database già deciso. È la **semantica minima osservabile** che qualunque componente selezionato dovrà dimostrare:

- **SOURCE_UNAVAILABLE**: volume atteso non verificato, nessuna interpretazione di delete; nessun trasferimento dalla sorgente.
- **BASELINED / DISCOVERED**: per-sorgente storico ignorato su scelta, oppure file da analizzare.
- **WAIT_STABLE**: file in crescita/trasferimento/lock; non inviare.
- **READY**: stat e fingerprint associati a una specifica identità sorgente.
- **REMOTE_PRESENT**: Fireshare conferma già presente: nessun upload.
- **UPLOAD_INTENT / TRANSFERRING**: intento durevole prima del primo POST; ogni errore dopo l'intento richiede recovery sicura.
- **ACCEPTED_NOT_INDEXED / VERIFY_PENDING**: 201 non significa completo; controllare indice e dati prima di dichiarare successo.
- **DONE**: verifiche finali effettive; il job può essere considerato completato.
- **NEEDS_REVIEW / FAILED**: contenuto cambiato, source non accessibile, stato remoto ambiguo, mismatch o fallimento permanente. Non ricaricare in loop senza prove.

**Invarianti da verificare:** due avvii concorrenti non processano lo stesso file; assenza volume non equivale a cancellazione; un file con stesso nome ma nuovi byte non usa il vecchio stato; dopo reboot/reconnect non si perde un esito accettato; un token fallito/permessi revocati non causano loop; originale non eliminato; segreti mai nel ledger o nei log. Confrontare ledger JSON P0 vs SQLite di Firesync solo dopo prove di concorrenza e migrazione.

## 10. Verifiche e PoC proporzionati (nessuno autorizzato da questo dossier)

**G0 — Read-only, senza toccare video personali:**
- Identificare tramite interfacce di sistema formato, accesso in sola lettura, volume e mount reale dell'SSD. Non leggere o trascrivere clip, percorsi sensibili o identità personali.
- Misurare numero approssimativo e formati ammessi con fixture o inventario aggregato autorizzato, non catalogare media reali senza consenso.
- Fissare tag/commit di Firesync, versione Python e librerie watch; censire come si avvia il worker sul Mac, senza installare.
- Confrontare in codice backend Fireshare il percorso MOV diretto e il contratto di recorded_at; nessun upgrade o modifica del server.

**G1 — Simulazioni locali senza servizi:**
- Directory temporanea simulata: baseline nuova-vs-storico, aggiunta file, rename, cartella assente e ricomparsa, riavvio a metà lavoro, doppia esecuzione, path riutilizzato da volume differente, clock/mtime alterati.
- Script/fixture MOV e MP4 sintetici; hash dell'effettivo input inviato; confronto tra watcher watchdog/watchfiles/polling; misurare I/O idle e rilevamento.
- Fault injection: file scompare a metà lettura, ledger non scrivibile, disco rimontato con nome cambiato, credenziali scadute (simulate), timeout/HTTP 202/201/409/404 simulati, nessun doppio POST dopo esito ambiguo.
- Gates: idempotenza della scansione, protezione originali, nessuna perdita della baseline, stato persistente e audit sintetico.

**G2 — Decisione motivata e PoC su ambiente autorizzato:**
- Confrontare port Firesync macOS (compilazione, packaging, watcher, unmount/network path, GPLv3) **contro** Clipper+watchdog/watchfiles+launchd, con tempo di integrazione stimato dopo la prova, non prima.
- Solo in seguito prova su SSD reale con file innocui sotto controllo e **espulsione sicura**, non scollegamento forzato durante scritture; usare dry-run iniziale e non eseguire POST verso Fireshare live senza piano separato.
- Se si intende usare token upload, verificare separatamente endpoint/permessi/readback su test sintetico e strategia recorded_at; P0 session-based non certifica questo ramo.

## 11. Decisioni che richiedono il proprietario (non anticipare)

1. **Worker F1:** valutare un componente Mac basato su Clipper+watcher OSS come baseline tecnica di PoC, oppure investire prioritariamente in un port di Firesync? È una scelta fra percorsi di studio, non adozione irrevocabile.
2. **Formato MOV:** possiamo valutare il caricamento del MOV originale senza remux quando il player/codec e Fireshare lo permettono, al fine di evitare il derivato temporaneo? Nessuna modifica automatica.
3. **Credenziali e date:** preferiamo mantenere sessione P0 sul Mac o studiare token-only con un percorso separato per recorded_at? Distinguere F1 trasporto da F2 arricchimento.
4. **Se sorgente offline dopo essere stata configurata:** comportamento della configurazione e dei retry; eventuale cambiamento di modalità storico/baseline dopo avvio resta aperto.
5. **Superficie di controllo:** prima studiare capacità esistenti e bisogni operativi; niente dashboard o app custom finché non dimostrate necessarie.

**Non servono ora altre decisioni** su futuro client remoto, iOS, AI, NAS specifici o notifiche avanzate: prima fissare il percorso F1 minimo e la sua fattibilità.

## 12. Sintesi della shortlist e prossimi gate

- **Conservare Fireshare come autorità di libreria e riusare il lavoro P0**: SUPPORTATO da codice locale e smoke sintetico live per il ramo session.
- **Valutare Firesync sul serio, ma non trattarlo come disponibile su macOS**: SUPPORTATO dal codice ufficiale e dal limite di network-path su Mac.
- **Confrontare watcher Python maturi + launchd** per il Mac e mantenere il ledger su storage persistente locale: ALTERNATIVA FATTIBILE IN PRINCIPIO, non ancora provata sul device.
- **Non aggiungere copie file intermedie per ottenere l'ingestione**: USER DECIDED; conversioni opzionali da verificare.
- **Escludere per ora sincronizzazione bidirezionale e workflow media generici come core F1**: raccomandazione derivata dal perimetro, rivedibile se cambia il bisogno.

**Gate di uscita della ricerca:** selezione di componenti con fonti/versioni bloccate, matrice criteri e limiti, PoC comparabile, esito di licenza, comportamento della data, scenari offline/riattacco e decisione del proprietario registrata prima di modificare l'architettura.

---

### Fonti principali, osservate il 2026-11-09

- Fireshare: [release](https://github.com/fireshare-app/fireshare/releases/tag/v1.9.0) · [API upload token](https://github.com/fireshare-app/fireshare/blob/v1.9.0/docs/UploadTokens.md) · [codice token](https://github.com/fireshare-app/fireshare/blob/v1.9.0/app/server/fireshare/api/upload_tokens.py) · [video details PUT](https://github.com/fireshare-app/fireshare/blob/v1.9.0/app/server/fireshare/api/video.py).
- Firesync: [README](https://github.com/fireshare-app/firesync/blob/main/README.md) · [Cargo/license](https://github.com/fireshare-app/firesync/blob/main/src-tauri/Cargo.toml) · [network-platform](https://github.com/fireshare-app/firesync/blob/main/src-tauri/src/watcher/network.rs) · [catch-up](https://github.com/fireshare-app/firesync/blob/main/src-tauri/src/watcher/catchup.rs) · [settle](https://github.com/fireshare-app/firesync/blob/main/src-tauri/src/watcher/settle.rs) · [ledger](https://github.com/fireshare-app/firesync/blob/main/src-tauri/src/ledger/mod.rs).
- Mac e OSS: [Apple NTFS](https://support.apple.com/it-it/101830) · [Apple Disk Utility](https://support.apple.com/en-az/guide/disk-utility/dskutl1005/mac) · [Apple launchd](https://support.apple.com/guide/terminal/script-management-with-launchd-apdc6c1077b-5d5d-4d35-9c19-60f2397b2369/mac) · [watchdog](https://github.com/gorakhargosh/watchdog) · [polling docs](https://python-watchdog.readthedocs.io/en/stable/api/observers_polling.html) · [watchfiles](https://watchfiles.helpmanual.io/) · [rclone copy](https://rclone.org/commands/rclone_copy/) · [Syncthing FAQ](https://docs.syncthing.net/users/faq) · [FileFlows pricing](https://fileflows.com/pricing).
