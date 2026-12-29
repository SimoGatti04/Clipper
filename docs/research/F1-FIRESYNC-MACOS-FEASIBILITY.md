# R1/F1 — Fattibilità del porting macOS di Firesync e funzioni mancanti

**Aggiornamento decisionale (2026-11-18):** le evidenze di fattibilità restano consultabili; raccomandazioni e scelte aperte del dossier non prevalgono sull’[ADR-0005](../decisions/ADR-0005-r1-core-and-workflow.md), che approva il Core locale Python/CLI per R1 stage 0. Firesync non è selezionato. Nessun port o test ulteriore è implicato.

**Data:** 9 novembre 2026. **Stato:** SOURCE VERIFIED, LOCAL CODE INSPECTED e preflight Mac; compilazione/runtime non dimostrati. Questo è un dossier di ricerca, non un'autorizzazione a modificare Firesync, Fireshare o Clipper. Il perimetro di prodotto è in [ADR-0004](../decisions/ADR-0004-pipeline-first-release.md), mentre il disegno R1 stage 0 è fissato in [ADR-0005](../decisions/ADR-0005-r1-core-and-workflow.md); il quadro di ricerca è [F1 Acquisition Deep Dive](F1-ACQUISITION-DEEP-DIVE.md).

**Versioni:** Firesync 1.2.0, checkout ufficiale pulito di main al commit **0285236e**, verificato sull'host Mac; link permanente: https://github.com/fireshare-app/firesync/tree/0285236e. Fireshare valutato su tag v1.9.0, compatibile con il P0 session-based già validato su video sintetico. Fonti future o main successivi NON sono implicitamente verificati.

## 1. Sintesi tecnica della fattibilità

Il **port macOS appare tecnicamente realistico**: Firesync è già un'app Rust/Tauri v2, ha codice per la menu bar su Mac, autoavvio LaunchAgent e dipendenza Keychain Apple. La maggiore criticità è trasformare il port in un uploader con le garanzie Clipper P0, e soltanto dopo completare il riconoscimento/metadati.

| Area | Evidenza | Valutazione provvisoria |
|---|---|---|
| Mac toolchain | Host Darwin arm64; Xcode CLT/Xcode disponibili; Rust/Cargo 1.99.1, host aarch64-apple-darwin; Node 26.5.0 e npm 12.2.1. | PASS prerequisiti di massima; non ancora app build. |
| Rust Cargo check | Il comando offline su checkout pulito si arresta sulla crate chrono non presente nella cache locale. Nessun download/installazione. | BLOCKED BY OFFLINE DEPENDENCIES, non FAIL del port. |
| Pacchetto Mac | Tauri supporta app/dmg macOS, ma bundle targets e workflow Firesync contengono Windows/Linux soltanto. | Da abilitare e collaudare, con firma/notarizzazione per distribuzione esterna. |
| UI e Keychain | Menu tray e LaunchAgent Mac presenti nel codice, keyring con apple-native. | Buona predisposizione, comportamento runtime non provato. |
| Acquisizione SSD | WatchedFolder, baseline e upload_existing, scan/catchup, ledger SQLite, upload in streaming. | Copertura esistente elevata; test reale mount/permissions mancante. |
| NAS macOS | In watcher/network.rs, su sistemi diversi da Windows/Linux is_network_path restituisce false. | BUG DI SUPPORTO per modalità Auto; WatchMode Scan è workaround da valutare. |
| Sicurezza risultato upload | queue/mod.rs marca done su 201 senza readback indicizzato e in alcuni errori riparte con POST. | GAP CRITICO rispetto al contratto fail-closed P0. |
| Data registrazione | Upload token e Firesync non includono recorded_at esplicito; lo scanner server però tenta metadata ffprobe e filename. | GAP CONDIZIONALE: misurare sulle clip Xbox rappresentative. |
| Classificazione gioco | Subfolder mappings, title templates, Fireshare game rules. Non risultano analisi visiva o scoring di confidenza dei frame. | F2 richiederà verifiche e, se necessario, arricchimento separato. |
| Licenza | Cargo.toml Firesync: GPL-3.0-only, Clipper MIT. | Fork GPLv3 da mantenere separato/compatibile nella distribuzione. |

**Nessun port è stato realizzato o avviato.** Un compilato non è sufficiente a considerare R1 affidabile.

## 2. Evidenze che facilitano il port

Fonti in Firesync 1.2.0:
- https://github.com/fireshare-app/firesync/blob/0285236e/src-tauri/Cargo.toml : dipendenze Tauri 2, keyring apple-native, notify, SQLite, upload Rust streaming; GPLv3.
- https://github.com/fireshare-app/firesync/blob/0285236e/src-tauri/src/lib.rs : MacosLauncher::LaunchAgent, single-instance, worker indipendenti dalla finestra, tray e updater.
- https://github.com/fireshare-app/firesync/blob/0285236e/src-tauri/src/tray.rs : comportamento tray esplicitamente previsto per Windows/macOS.
- https://github.com/fireshare-app/firesync/blob/0285236e/src-tauri/tauri.conf.json : icona icns presente; bundle targets Windows e Linux, nessuna distribuzione Mac.
- https://github.com/fireshare-app/firesync/blob/0285236e/.github/workflows/release.yml : matrix release Windows e Ubuntu, non macOS.
- https://v2.tauri.app/start/prerequisites/ e https://v2.tauri.app/distribute/sign/macos/ : macOS supportato dal framework, necessaria firma/notarizzazione per release scaricata e distribuita; sviluppo e packaging sono gate distinti.

**Verifica fatta su Mac mini tramite agente limitato:** clone pubblico solo in scratch ignorato sotto Clipper/.private/research-firesync-macos, senza modificare file tracciati, nessun accesso al server o ai media. Git HEAD 0285236e; toolchain Rust/Cargo e Node presenti. Comando cargo check --offline --manifest-path (clone)/src-tauri/Cargo.toml --target aarch64-apple-darwin: exit 101, crate chrono non risolvibile dalla cache offline. Mancano anche dipendenze frontend già installate. **Il risultato NON prova né confuta la compilazione di Firesync su macOS.** Non installare automaticamente dipendenze per aggirare il gate.

**Rilascio futuro:** distinguere macOS debug per un singolo Mac dal DMG pubblico firmato/notarizzato. Prima della distribuzione serviranno bundle target Mac, test menu bar/startup/update e strategia dell'updater multi-piattaforma. Non introdurre una release Mac nella pipeline ufficiale senza autorizzazione o accordo con upstream.

## 3. Acquisizione da SSD: coperture e punti da adattare

**Già disponibili:**
- https://github.com/fireshare-app/firesync/blob/0285236e/src-tauri/src/config.rs : WatchedFolder con WatchMode Auto/Events/Scan, AfterUpload Keep/Trash/Delete (default Keep), regole, cartelle, titoli e giochi.
- https://github.com/fireshare-app/firesync/blob/0285236e/src-tauri/src/commands.rs : add_folder registra baseline prima del watch; upload_existing=true ne promuove i file per import storico. **Scelta storico vs nuovi per sorgente sostanzialmente già implementata**.
- https://github.com/fireshare-app/firesync/blob/0285236e/src-tauri/src/watcher/mod.rs e https://github.com/fireshare-app/firesync/blob/0285236e/src-tauri/src/watcher/catchup.rs : scan/reconnect per folder, recupero file persi mentre watcher era assente, eventi removal ignorati per non cancellare il ledger; Sweep e WatchMode Scan.
- https://github.com/fireshare-app/firesync/blob/0285236e/src-tauri/src/ledger/mod.rs : SQLite WAL, file state, marker e storico per (folder_id,path).
- https://github.com/fireshare-app/firesync/blob/0285236e/src-tauri/src/api/upload.rs : file stream, senza staging/copia integrale preventiva sul Mac.
- https://github.com/fireshare-app/firesync/blob/0285236e/src-tauri/src/watcher/settle.rs : stabilizzazione via size/mtime. Sul Mac non c'è prova Windows-style di lock esclusivo, quindi verificare download Xbox e file in scrittura.

**Delta specifici:**
1. **Mount SSD sicuro** — la chiave dei file nel ledger è path+folder_id, non un identificativo del volume; same /Volumes/nome può essere montato da un altro SSD. Proposta da validare: identità fisica del volume con controllo prima di scansione/upload e stato SOURCE_UNAVAILABLE, senza scrivere metadati sul disco.
2. **NAS Mac** — https://github.com/fireshare-app/firesync/blob/0285236e/src-tauri/src/watcher/network.rs: Auto non riconosce share Mac. Workaround tecnico già disponibile: WatchMode Scan forza polling, ma serve verificare la semantica sulla rete e automatizzare la scelta solo se utile.
3. **Sorgente assente durante job** — fallimento nell'aprire file già sparito può essere classificato Permanent; al mount il file torna ma il job failed potrebbe richiedere intervento. Proposta: sospendere pending e recuperare al ritorno, senza nuovo POST se precedentemente incerto.
4. **Timestamp/marker catch-up** — la scelta di inviare o tenere in revisione un file scoperto successivamente dipende anche da creation/mtime e watermark, con margine 120 secondi. I due percorsi Xbox/SSD potrebbero conservare o cambiare date. Test con fixture e, solo con consenso, con file innocui reali.
5. **Originali** — il prodotto R1 non deve eliminare clip dall'SSD. Firesync offre Trash/Delete oltre a Keep: scegliere Keep in modo vincolante per R1; nessuna rimozione automatica anche dopo 201/409.
6. **Permessi macOS** — Apple: https://developer.apple.com/documentation/bundleresources/information-property-list/nsremovablevolumesusagedescription e https://developer.apple.com/documentation/bundleresources/information-property-list/nsnetworkvolumesusagedescription: l'accesso a dischi rimovibili e volumi rete può chiedere consenso; prevedere descrizioni privacy e selezione esplicita di cartella, non assumere lettura headless senza consenso.

## 4. Tre gap critici rispetto alla robustezza P0

**G1 — Falso successo su 201.** In Firesync queue/mod.rs, ramo UploadResult::Accepted, ledger.mark_done viene eseguito immediatamente su HTTP 201. Ma https://github.com/fireshare-app/fireshare/blob/v1.9.0/docs/UploadTokens.md definisce 201 come file ricevuto, scansione in background iniziata. Clipper P0 è passato soltanto dopo GET indicizzato e verifica titolo/data/ID. **Proposta:** stato ACCEPTED_NOT_INDEXED → VERIFY_PENDING → DONE con readback riuscito; nessun done a fronte di esito incompleto.

**G2 — POST in esito ambiguo e preflight fallito.** In queue/mod.rs se GET token/exists fallisce, Firesync può procedere all'upload. In send_chunked, errore retryable sull'ultimo chunk produce Restart, che può reinviare byte già accettati quando la risposta finale è stata persa. Anche requeue_interrupted riavvia upload rimasti in esecuzione. **Proposta:** riconciliare esito remoto con stato/journal persistente; preflight indisponibile non deve autorizzare un POST potenzialmente duplicato; se accettazione incerta, bloccare nuovi POST finché non si determina la sicurezza del retry. Un GET exists=false immediato non prova che una scansione asincrona non si completi più tardi. Preservare invarianti P0; non copiare meccanicamente il client Python nel Rust.

**G3 — Identità file e volume.** SQLite distingue path e size/mtime, ma il percorso può essere riusato da un altro volume e un file può cambiare byte con lo stesso size/mtime. Proposta: identificatore sorgente/volume più filename relativo e xxh3_128 dei byte effettivi; protegge dedup e recupero, da misurare su SSD e testare con sostituzione percorso.

**Conclusione:** queste modifiche sono più significative della parte Mac GUI. Prima di adottare Firesync R1 si deve dimostrare con mock Fireshare: 201 prima del GET, final-chunk timeout con server forse accettato, GET 5xx, 409, revoca token, crash, ricollegamento e doppio processo. In ogni scenario niente doppio POST non giustificato, niente falsi done, originale intatto.

## 5. Funzione mancante evidenziata: recorded_at

**Fonte server v1.9.0**:
- https://github.com/fireshare-app/fireshare/blob/v1.9.0/app/server/fireshare/api/upload_tokens.py : token multipart permette title/folder/game/game_id/tag_ids; non registra campo recorded_at.
- https://github.com/fireshare-app/firesync/blob/0285236e/src-tauri/src/api/upload.rs : UploadMeta non prevede recorded_at.
- **Ma** https://github.com/fireshare-app/fireshare/blob/v1.9.0/app/server/fireshare/cli.py : lo scanner crea Video.recorded_at usando util.extract_date_from_file.
- https://github.com/fireshare-app/fireshare/blob/v1.9.0/app/server/fireshare/util.py : prima tag ffprobe (creation_time/date/...); poi pattern filename (YYYY-MM-DD e altri); infine mtime. ATTENZIONE: se manca una fonte corretta, l'mtime può essere quello del trasferimento server, non il tempo di cattura. La rimozione dell'offset senza conversione in alcuni formati rende ambiguo anche il fuso.
- https://github.com/fireshare-app/fireshare/blob/v1.9.0/app/server/fireshare/api/video.py : PUT dettagli session-auth consente di correggere la data; Clipper P0 ha verificato il percorso in smoke sintetico.

**Diagnosi:** il campo mancante nell'upload token è un gap di controllo esplicito, non la prova che ogni data sia errata. Fare prima test D0 con MP4/MOV sintetici dai metadati rappresentativi dei due percorsi Xbox; confrontare data cattura attesa, data Fireshare letta e fuso.

Se D0 non copre i casi importanti, alternative da valutare:

| Variante | Che cosa modifica | Vantaggi e rischi |
|---|---|---|
| **D1 — arricchimento dopo indicizzazione** | Firesync attende indexed, un componente con permessi/session Fireshare usa PUT data e verifica readback. | Riusa P0 e non modifica server; sul futuro client remoto servirebbe separare credenziali con privilegi maggiori dal token upload. |
| **D2 — campo recorded_at nativo nel token** | Patch upstream/server: validazione form, passaggio al processo scan e memorizzazione controllata; patch client Firesync. | Contratto uniforme per client futuri; richiede manutenzione API e test su ogni versione Fireshare. Non assumere patch banale. |
| **D3 — endpoint token limitato ai media propri** | PATCH/PUT scoped a owner e campi ammessi, autenticato con token dedicato. | Riduce necessità di password complete ma aumenta superficie API, permessi e condizioni di race. Non necessario senza prova. |

**Ricerca prima del coding:** confrontare D0 con sample rappresentativi e decidere se serve D1/D2. Non aggiungere un secondo updater che sovrascrive i metadati già corretti dal server. F2 definirà provenienza e priorità di titolo/data con correzioni manuali.

## 6. Inclusione delle altre funzioni Clipper

**Già in Firesync/Fireshare:** regole per cartella o sottocartella, associazione gioco esistente, titolo template, tag, opzioni/upload token, stato per file e interfaccia di attività. Si può sfruttare la GUI esistente per non sviluppare subito un altro client.

**Mancano o non sono dimostrate:**
- Riconoscimento gioco dal contenuto visivo di video/screenshot; punteggio di confidenza, gestione errori e revisione manuale avanzata.
- Scrittura esplicita di recorded_at con token.
- Verifica post-indicizzazione e finalizzazione con semantica equivalente al P0.
- Correlazione robusta a una sorgente SSD fisica.

**Alternative di integrazione F2, OPEN:** usare prima l'estrazione nativa Fireshare; per gap dimostrati, Clipper Python resta un processo MIT separato che analizza video/screenshot e restituisce metadati candidati tramite contratto versionato da definire. Firesync GPL rimane owner di watcher, coda e upload; Fireshare rimane owner dei video e dei metadati finali. Non duplicare l'upload P0 in Python mentre Firesync invia lo stesso file. La CLI Clipper attuale unisce analisi e upload: per trasformarla in componente di arricchimento occorrerebbe separare l'analisi, non invocare il flusso completo.

Firesync oggi usa Tauri commands per la sua UI; non è dimostrata una plugin API pubblica di riconoscimento. Non scrivere direttamente in SQLite Firesync come scorciatoia: romperebbe ownership e compatibilità aggiornamenti. Studiare subprocess/IPC locale, un endpoint intenzionale o patch mirata, soltanto dopo decisione.

## 7. Licenza e modelli di adozione

**Firesync è GPL-3.0-only; Clipper MIT.** Fonte https://github.com/fireshare-app/firesync/blob/0285236e/src-tauri/Cargo.toml. La https://www.gnu.org/licenses/gpl-faq.html.en distingue programmi separati comunicanti da un unico programma derivato. Una modifica al codice Firesync distribuita come fork resta soggetta agli obblighi GPLv3. L'uso privato e la distribuzione non hanno le stesse conseguenze. Integrare codice GPL nel progetto MIT richiede valutazione prima di distribuire; uno strumento Clipper MIT separato che comunica attraverso confini sostanziali può restare distinto. Questa è analisi architetturale, non parere legale.

**Modelli da comparare:**
- **B1 Port GPL separato, upstream-first:** un fork di Firesync solo se necessario, patch Mac e qualità generiche da proporre upstream; Clipper MIT rimane indipendente per F2. Maggior riuso del prodotto e della GUI, ma costo mantenimento del fork.
- **B2 Firesync già compilato come componente esterno:** tentativo di eseguire la base e usare le sue capacità senza personalizzazioni. Non basta per semantica P0 e data, quindi solo PoC di compatibilità, non candidato finale invariato.
- **A Clipper P0 + watcher/macOS:** alternativa di riferimento, non scelta; meno vincoli GPL, ma dobbiamo sviluppare watcher/ledger/UI che Firesync possiede già.
- **B3 Monolite con copia codice Firesync in Clipper:** non favorito finché i costi di refactor e gli obblighi di licenza non siano chiari.

**Principio:** riutilizzare il codice dove è già maturo; evitare fork permanente grande o due processi concorrenti per lo stesso upload. Se upstream accoglie Mac e fix generici, manutenzione B1 diminuisce; nessuna accettazione da presumere.

## 8. PoC e gates proposti, NON ancora implementazione

1. **Build Mac:** dipendenze frontend e Cargo in scratch isolato, versione pinned; cargo check e npm build; distinguere errori toolchain/crate da errori di codice. Per farlo occorre autorizzare esplicitamente download/risoluzione dipendenze e test. Non serve toccare l'SSD né Fireshare.
2. **Runtime GUI/privilegi Mac:** aprire applicazione di sviluppo con token fittizio, tray e chiusura finestra, keychain, LaunchAgent disattivabile, TCC volumi rimovibili e rete. No upload reale.
3. **Watcher offline su directory sintetica:** backfill vs baseline, scrittura lenta, sparizione e riapparizione, rename, conflitto path di altro volume, coda/ledger al reboot, assenza != delete.
4. **Protocollo con mock:** 201 ma non indexed, ultimo chunk incerto, 202/409/401/5xx, disconnessione sorgente, idempotenza e chiusura concorrente; verificare invarianti P0.
5. **Data Xbox/Fireshare:** verifica D0 di scanner nativo con file sintetici rappresentativi; scegliere D1/D2 soltanto se serve.
6. **Rilascio:** bundle Mac ARM64, privacy prompt, signing/notarization per distribuzione esterna, updater Mac; licenze e attribuzioni del fork.

**Criterio per scegliere B1:** dopo PoC il port deve avviarsi e recuperare mount su Mac, preservare originali, poter raggiungere affidabilità P0 senza duplicare upload/ledger e mantenere un perimetro di patch manutenibile. Altrimenti rivalutare A (Clipper + componenti macOS).

## 9. Stato e raccomandazione da discutere

**VERIFIED:** port è promettente, diversi componenti Mac già presenti, source SHA pinned, toolchain Mac disponibile. **UNVERIFIED:** compilazione Mac completa (cargo --offline bloccato da chrono), comportamento SSD/NAS reale, runtime Tauri, idempotenza post errori in ambiente Clipper, correttezza date Xbox, distribuzione macOS.

**Proposta per il prossimo passo:** non scartare Firesync e non sceglierlo per sola ricchezza funzionale. Autorizzare un PoC di compilazione/runtime isolato e in parallelo formalizzare i tre delta più importanti: (G1) 201 ≠ done, (G2) no POST dopo risultato ambiguo, (G3) identità sorgente/volume. Valutare subito D0 sulla data prima di decidere di cambiare Fireshare. Il confronto finale col percorso A rimane aperto; eventuale fork e integrazione F2 vanno scelti insieme al proprietario.

---
**Fonti e responsabilità:** sorgenti ufficiali di Firesync al commit indicato, Fireshare v1.9.0, documentazione Tauri 2/Apple/GNU. Nessun codice applicativo è stato modificato; nessuna richiesta a Fireshare, uso dell'SSD o ripetizione dello smoke.
