# ADR-0002 — Una sola repository pubblica per Clipper e app iOS

- **Stato decisionale:** ACCEPTED (obiettivo e vincoli confermati dal proprietario)
- **Stato esecutivo:** R09-A PRIVATE PREPARATION; R08 CLI QA TARGETED PASS; [ADR-0003](ADR-0003-public-release-choices.md) MIT/APPICON/CLEAN GENESIS ACCEPTED; pubblicazione bloccata dai gate residui.
- **Data:** 2026-10-28
- **Ambito:** codice CLI Python, app iOS/iPadOS, documentazione e relativi test
- **Collegamento:** [ADR-0001 — Reuse-first](ADR-0001-reuse-first.md)

> **Nota di esecuzione R09-A:** ADR-0003 ha successivamente approvato una nuova AppIcon originale e un clean genesis pubblico, mantenendo intatta in privato la storia iOS originale. Le sezioni storiche seguenti restano parte del record decisionale.

## Contesto

Clipper si trova attualmente in `workspace privato dell'owner` con la CLI Python alla radice, l'app SwiftUI sotto `ClipperApp/` e nuova documentazione sotto `docs/`. Nell'ispezione iniziale la root non mostrava una directory `.git`; `ClipperApp/` contiene invece un repository Git annidato. La sua effettiva situazione remota, gli eventuali altri checkout e la storia completa devono essere verificati da un agente locale prima di una migrazione.

L'utente vuole un'unica **repository pubblica** che comprenda Clipper e app iOS. È preferibile recuperare e riordinare il repository esistente, preservando la cronologia; può essere rinominato se utile. Non è desiderato pubblicare due repository indipendenti o perdere il lavoro già svolto.

La root contiene materiale locale che **non può essere trattato automaticamente come sorgente pubblicabile**: `config.yaml` con credenziali, `processed.json` con stato reale e potenziali dati privati, `venv/`, cache e configurazioni personali. Non pubblicare la cronologia o una copia dei file senza verifica.

## Decisione approvata

1. Unificare CLI Python e client iOS/iPadOS, documentazione e test in **una sola repository Git pubblica**.
2. **Riutilizzare il repository Git esistente** come base preferita, preservandone storia e identificatori quando tecnicamente e legalmente possibile; se esiste un remote associato, preferire il suo riutilizzo/rename rispetto a crearne un altro.
3. Riordinare la struttura in modo semplice e coerente con le convenzioni di `development-environment` e con il principio reuse-first, senza introdurre layer, pacchetti o servizi non necessari.
4. Se utile, rinominare repository e percorsi. Il nome finale e la struttura precisa sono **decisioni esecutive aperte** fino alla ricognizione di Git, CI/Xcode, riferimenti e vincoli di pubblicazione.
5. Tenere la configurazione sensibile e lo stato privato separati dal codice pubblico, con file di esempio non segreti e istruzioni chiare.
6. Non duplicare Fireshare o altri progetti di terze parti all'interno della repository, salvo scelta di riuso/vendoring esplicita con licenza e piano aggiornamenti verificati.

**Questa approvazione riguarda il target architetturale. Non autorizza automaticamente una pubblicazione immediata, un reset Git, riscrittura della history, eliminazione di file, modifica di credenziali/server o upgrade di Fireshare.**

## Bozza di struttura (solo candidata, non vincolante)

```text
Clipper/
  AGENTS.md
  README.md
  LICENSE                 # solo dopo decisione sulla licenza
  .gitignore
  docs/
    ARCHITECTURE.md
    STATUS.md
    ROADMAP.md
    decisions/
    research/
  cli/                    # codice Python, packaging, tests e config.example
  apps/
    ios/                  # progetto Xcode e codice SwiftUI
  .github/                # CI/workflows solo quando giustificati e verificati
```

Rispettare layout idiomatico della CLI e la struttura Xcode; il riordino non deve imporre una conversione inutile dei target iOS. La collocazione degli script, test e moduli Python va scelta sulla base della loro responsabilità concreta.

## Preflight obbligatorio prima di qualsiasi migrazione Git/pubblicazione

1. **Mappa completa Git:** individuare repository locali e remote, HEAD, branch, tag, worktree, commit non pubblicati, file tracciati/non tracciati, sottorepository e modifiche correnti. Verificare se il remote esistente è effettivamente quello da riutilizzare e se ha storia/contenuti differenti. Nessun reset/rebase/detach/destroy durante il preflight.
2. **Conservazione:** preparare un piano verificabile che conservi commit e delta locali esistenti; usare un worktree/checkout di staging **solo dopo** aver controllato ownership e stato, senza toccare il checkout principale finché non è verificato. La mera presenza dei singoli file altrove non è prova di conservazione dello stato composito.
3. **Audit di pubblicabilità:** classificare sorgenti, segreti, log, registri di clip, cache, credenziali, endpoint privati, username, percorsi personali, file mediatici, artefatti e configurazioni locali. Controllare **anche tutta la history che si intende rendere pubblica**, non soltanto lo stato attuale. Presentare report **senza rivelare valori segreti**.
4. **Credenziali:** decidere con il proprietario cosa va ruotato/revocato in modo sicuro se valori sensibili sono stati esposti o entrati in una storia pubblicabile. La pulizia del file di lavoro non cancella i segreti nei vecchi commit.
5. **Compatibilità:** valutare riferimenti a percorsi, Xcode project/workspace, test, script e ambiente Python. Definire verifiche da svolgere dopo lo spostamento.
6. **GitHub:** verificare nome/owner, visibilità, policy di branch, GitHub Actions e necessità di rename di repository, tenendo presente redirect e riferimenti esterni. Se la repository non ha un remote, proporre la procedura che preserva comunque la storia locale.
7. **Licenze terze e licenza propria:** distinguere repository visibile pubblicamente da software open source riutilizzabile. La scelta di licenza del codice Clipper resta **OPEN**; verificare obblighi di dipendenze e codice eventualmente copiato.

Nessun upload/push pubblico prima di controlli passati, eventuale sanificazione della storia necessaria, revisione dei file staged/commit e autorizzazione esplicita all'operazione pubblica.

## Piano di migrazione proposto (soggetto a preflight)

- **M0 — Audit in sola lettura:** inventario Git, codice, segreti, contenuti privati e dipendenze; rapporto di fattibilità e possibili rischi.
- **M1 — Proposta di struttura:** layout finale e strategia di riuso del repository/remote, gestione storia, configurazione, licenza; diff atteso e test di accettazione.
- **M2 — Preparazione in area Git isolata:** preservare dati e stato, riorganizzare codice e documenti, introdurre `.gitignore` e configurazione d'esempio, migrare o sostituire i riferimenti ai percorsi senza toccare produzione.
- **M3 — Convalida:** verificare continuità Git, assenza segreti e materiale privato in HEAD e nella storia destinata alla pubblicazione, test/install CLI, build/test Xcode dove disponibili, docs e packaging; confronto contro baseline.
- **M4 — Pubblicazione controllata:** solo quando il proprietario approva visibilità, eventuale rename e licenza; confermare remote, branch predefinito, link e workflow; non dichiarare successo prima della verifica pubblica.
- **M5 — Retire vecchia struttura:** soltanto dopo aver provato che lo stato composito è conservato e nessun checkout/consumer ne dipende.

Le fasi di **ricerca Fireshare/Firesync/OSS** possono svolgersi in parallelo al preflight read-only, ma i lavori che cambiano codice devono essere coordinati con la migrazione.

## Alternative

- **Due repository CLI/app:** scartata esplicitamente per questo progetto.
- **Nuova repository con perdita della cronologia precedente:** non ammessa come default; ammissibile solo come proposta motivata quando la storia esistente non è pubblicabile in sicurezza o non è recuperabile, con preservazione privata verificata.
- **Riutilizzo del repository iOS come origine unica:** scelta preferita da verificare. Audit R01: unico repository locale individuato, un commit iniziale senza remote e modifiche non committate da preservare.
- **Repository pubblico immediato senza audit:** scartato per rischio di segreti e dati personali.

## Implicazioni

- Un'unica fonte di verità per scelte architetturali, documentazione e issue.
- Un solo ciclo Git per il codice Clipper, ma **build e dipendenze restano indipendenti** tra Swift/Xcode e Python; monorepo non significa eseguibili/servizi accorpati.
- Possibile necessità di aggiornare identificativi Xcode, riferimenti negli script e URL di progetto solo se materialmente necessario.
- Una license del progetto sarà oggetto di scelta specifica; il fatto che la repository sia pubblica non equivale a licenziare automaticamente ogni file per riuso.
- Condivisione di codice open source esterno solo secondo [ADR-0001](ADR-0001-reuse-first.md), evitando vendoring e fork superflui.

## Evidenze successive — CLIPPER-R01 (28 ottobre 2026)

Secondo il report R01 sintetizzato dal supervisore, esiste un solo repository locale annidato (un commit, nessun remote, lavoro iOS in gran parte uncommitted) e la root Python/documenti non è versionata. La ricerca GitHub mirata non ha trovato un remote. Il progetto contiene materiale privato e la history attuale include metadati da sanificare o accettare esplicitamente prima della pubblicazione.

**Conseguenza operativa:** conservare una copia privata esatta del repository e del working tree, poi preparare in un'area isolata una storia candidata pubblicabile. Non riscrivere mai l'originale e non esporre i metadati storici per inerzia. L'obiettivo di preservare la storia non deve superare i vincoli di privacy: la storia originale può rimanere recuperabile privatamente se si rende necessario pubblicare una lineage sanificata. Nessun push senza audit completo, test e decisione esplicita.

## Aggiornamento CLIPPER-R02 — 28 ottobre 2026

L'agente Infra/Git ha riferito la preparazione di una candidate monorepo privata con layout `cli/`, `apps/ios/` e `docs/`, preservando separatamente il commit storico e il lavoro originale. Il candidato è `unborn` con 52 file staged e nessun remote; nessun push. **R02 accettato con condizioni**, non equivale a pubblicabilità. Le differenze di timestamp/xattr macOS sono documentate ma non dimostrano perdita di contenuto. I 46 PNG referenziati dall'app non sono staged e la compilazione riportata dipende da file privati: non è ancora una build da clone pubblico. Scanner dedicato/licenze non verificati. Prossimo task: CLIPPER-R03, QA indipendente.

## Aggiornamento CLIPPER-R03 — 29 ottobre 2026

Il QA indipendente ha verificato che il candidato dei soli 52 file staged non ricostruisce correttamente l'asset catalog dell'app iOS: 46 PNG privati non staged sono ancora referenziati. La documentazione pubblicabile nello staging è stata abbreviata e diverge dagli ADR completi e dalla matrice di ricerca; la CLI richiede una semantica stabile e documentata di configurazione e registro privati. Lo scanner dedicato dei segreti non è stato eseguito e le scelte di licenza, diritti sugli asset e identità pubblica sono aperte. Nessun push/commit è stato eseguito.

Il report distingue errori `actool` causati da file mancanti dai problemi di toolchain/simulatore: **una build da sorgente versionato resta non dimostrata**. Un `.gitignore` non risolve riferimenti ad asset assenti; una LICENSE assente non vieta l'hosting pubblico GitHub, ma lascia indeterminati i diritti di riuso. La giustificazione permanente di eccezioni ATS richiede verifica concreta, non una presunzione.

Prossimo task CLIPPER-R04: remediation **solo nella candidate privata**, senza commit/pubblicazione; completamento della monorepo pubblicabile e primo commit subordinati a decisioni del proprietario e a un controllo indipendente successivo.

## Aggiornamento CLIPPER-R04 — 29 ottobre 2026

Infra/Git ha riferito remediation privata del candidato: `main` ancora unborn, 58 file staged, zero commit/remote, ripristino integrale dei documenti canonici e della matrice reuse-first, nuovi override CLI per config e registro, regole `.gitignore` e controllo Infisical in modalità file-tree senza rilevazioni. L'originale e lo snapshot precedente risultano preservati secondo report; il supervisore non ha ripetuto tali verifiche.

Il catalogo icone resta non ricostruibile da staged: `Contents.json` continua a referenziare 46 PNG ignorati; `actool` clean-room FAIL. `.gitignore` corregge la regola condivisa ma **non** i riferimenti a risorse mancanti. La scansione `infisical scan --no-git` copre file, non cronologia; il prossimo controllo dovrà usare un export dell'index e, una volta presente, analizzare separatamente la futura history pubblica. Le scelte del proprietario su asset, licenza e identità/lineage non sono state compiute.

**Verdetto:** R04 remediation partial / prossimo CLIPPER-R05 verifica QA indipendente; nessun commit o push approvato. Il consolidamento finale in GitHub resta subordinato a gate distinto.

## Aggiornamento CLIPPER-R05 — 29 ottobre 2026

Il QA indipendente R05 ha confermato che docs e ignore di R04 sono stati corretti e che lo scanner Infisical v0.43.87 su export dei 58 staged ha rilevato zero segreti con test sintetico positivo. **Ha però trovato una regressione HIGH confermata staticamente dal supervisore:** `DedupChecker.mark_processed()` inoltra due keyword arguments non accettati dalla funzione module-level `mark_as_processed()`, bloccando la registrazione locale delle clip; il percorso `--fix` legge/scrive un `processed.json` hardcoded anziché rispettare gli override. Il nuovo task R06A correggerà i due flussi in candidate privata senza nuovi commit o push.

**Restano aperte** le decisioni proprietario su diritti/sostituzione AppIcon e build clean-room, LICENSE, identity/lineage. La candidate resta unborn, zero remote/commit secondo R05. La pubblicazione resta BLOCCATA.

## Aggiornamento CLIPPER-R06A — 29 ottobre 2026

Il report Infra/Git R06A e la lettura statica del codice confermano che le chiamate `DedupChecker.mark_processed` → `mark_as_processed` e `--fix` → `game_fixer` condividono ora il resolver `_log_path`; sono stati aggiunti 9 test sintetici dichiarati PASS. Candidate riferita: 59 file staged, zero commit, zero remote. Il supervisore non ha rieseguito i test.

**Finding aggiuntivi di correttezza:** `process_clip` dichiara `status=ok` quando la scrittura del registro fallisce e anche quando il client Fireshare è assente; `_load_log` può trattare un registro malformato/illeggibile come vuoto e poi sovrascriverlo. Questi comportamenti erano preesistenti a R06A ma sono bloccanti per un esito affidabile. Il prossimo CLIPPER-R06B deve correggerli con test completamente sintetici, senza redesign Fireshare o nuovi componenti.

**Pubblicazione ancora bloccata:** AppIcon e diritti PNG, LICENSE e autore/lineage pubblica non approvati; test clean-room iOS e scan della futura history non completati. Nessun commit/push autorizzato.

## Aggiornamento CLIPPER-R06B — 29 ottobre 2026

Il report Infra/Git e la revisione statica R06B confermano l'implementazione di esiti `partial`/exit code nonzero per upload accettato con persistenza locale fallita, fail-fast quando il client Fireshare è assente e protezione fail-closed del registro con scrittura temporanea+replace. L'agente dichiara 19 test PASS, candidate `main` unborn e 60 file staged; il supervisore non ha rieseguito i comandi.

**Rischio nuovo da verificare:** `fix_game_name` compie mutazioni prima della lettura del registro; un `ProcessedLogError` può lasciare il filesystem parzialmente modificato perché `main --fix` intercetta l'eccezione senza un handle di transazione per il rollback. CLIPPER-R07 richiede una riproduzione sintetica indipendente e una correzione strettamente mirata solo se il rischio è confermato.

**Pubblicazione ancora bloccata:** 46 PNG AppIcon non staged, licenza scelta da owner ancora OPEN, identità pubblica/clean genesis da approvare e verifica del primo commit/history non applicabile allo stato unborn. Nessun push o commit autorizzato.

## Aggiornamento CLIPPER-R07 — 29 ottobre 2026

Il QA indipendente R07 ha ripetuto i 19 test R06A/R06B (19 PASS) e verificato i flussi normali con mock. Ha **riprodotto due HIGH** nel comando legacy `--fix`: (1) spostamenti/rename/NFO prima della validazione del registro possono persistere dopo un errore senza rollback; (2) la scrittura diretta via `Transaction.write_file` può troncare `processed.json`, bypassando la scrittura atomica. Due criticità MEDIUM riguardano UTF-8/schema incompleto e rollback best-effort non comunicato. Prossimo incarico R07B limitato a fail-closed preventivo, scrittura atomica nel `--fix`, compensazione e segnali di rollback verificabili, con failure-injection test sintetici.

Snapshot R02 verificato 2.009/2.009 dal QA; il registro storico reale conserva l'hash, ma mtime/ctime differiscono dalla baseline senza causa accertata. Candidate riportata `main` unborn, 60 staged, zero commit/remote, scan Infisical su export staged 0 finding. Pubblicazione GitHub ancora **NON AUTORIZZATA**: AppIcon/46 PNG non versionati, LICENSE e identità/lineage pubblica ancora da scegliere; clean-room iOS e scan della futura history restano gate separati.

## Aggiornamento CLIPPER-R07B — 29 ottobre 2026

Infra/Git riferisce remediation transazionale del ramo --fix con preflight del registro, scrittura atomica anche per NFO/log, rollback/commit con risultato verificabile, gestione di errori UTF-8/schema, protezione collisioni e aggiornamento di entry path-bounded. I file e le firme principali sono stati controllati staticamente dal supervisore. L'agente riporta **39/39 test PASS**, anche da export dei soli **61 staged**, e scan Infisical file-tree senza findings. **R07B accettato per QA indipendente R08**, non release.

Il comando `git write-tree` sul checkpoint pre-R07B ha alterato metadata/cache-tree del suo index pur lasciando invariati contenuto e entry logiche (AGENT REPORTED). Registrata deviazione procedurale: in R08 vietate scritture ai checkpoint, inclusi metadata Git; nessuna normalizzazione cosmetica. Non equivale a perdita della storia.

**Stato pubblicazione:** sempre BLOCCATO. Le 46 PNG AppIcon non sono ridistribuibili senza verifica e non sono staged; è aperta la licenza del progetto, l'identità/lineage Git pubblica e il gate di build iOS clean-room. Il primo commit e la history scan richiedono decisioni e autorizzazione distinte. Nessun push/commit autorizzato.

## Aggiornamento CLIPPER-R08 — 29 ottobre 2026

Il QA indipendente R08 ha ripetuto **39/39 test da un export dei soli 61 staged** e **28/28 scenari fault injection indipendenti**, senza errori o skip. Tutti i quattro finding R07 sono **VERIFIED CLOSED** e non sono state rilevate regressioni R07B direttamente dimostrate. Il gate di correzione tecnica della CLI è quindi **CLOSED** nel suo perimetro; non sono necessari nuovi audit generici senza un difetto concreto.

Snapshot R02 (2.009/2.009 entità) e checkpoint pre-R04/pre-R06A/pre-R06B/pre-R07B sono riportati con integrità logica PASS; le differenze di cache-tree metadata del checkpoint pre-R07B restano una riserva non funzionale e non sono state riparate. Il registro storico conserva SHA-256 invariato, nonostante variazioni dei timestamp senza causa accertata. Candidate `main` unborn con 61 staged e zero remote/commit; scanner Infisical sul file-tree staged senza rilevazioni, storia non scansionabile finché il primo commit non esiste.

**Aggiornamento successivo in ADR-0003:** il proprietario ha confermato MIT, nuova icona originale e clean genesis. La situazione sopra descrive il checkpoint R08, non più le scelte attualmente aperte. R09 è avviabile come preparazione privata, mentre grafica finale, dati copyright/identità e target GitHub richiedono ancora verifica e approvazione nei rispettivi gate. Nessun commit o push.

## Conferma decisioni di pubblicazione — 29 ottobre 2026

Il proprietario ha **APPROVATO esplicitamente** le seguenti scelte, formalizzate in [ADR-0003](ADR-0003-public-release-choices.md): **licenza MIT** per il codice originale Clipper; **sostituzione dei 46 PNG AppIcon con nuova grafica originale** (design definitivo ancora da presentare e approvare); **clean genesis Git per la storia pubblica** preservando integralmente l'originale iOS storico in privato. Non riproporre le tre scelte come ancora aperte.

**CLIPPER-R09 READY per preparazione privata:** Infra/Git può predisporre licensing e packaging, rispettando verifica titolarità, e Design/iOS può creare bozze originali. L'integrazione finale richiede approvazione visiva dell'icona. I dettagli GitHub noreply/copyright/target e primo commit/push richiedono verifiche e autorizzazioni successive. Nessun remote o contenuto pubblicato.

## Conferma grafica e naming R09-D — 29 ottobre 2026

Il proprietario ha visionato le tre proposte e ha approvato **A «Clip Stack» sia per la grafica sia per il nome pubblico dell'app**. L'integrazione della nuova AppIcon e del display name `Clip Stack` è disciplinata da [ADR-0003](ADR-0003-public-release-choices.md) e R09-B. Il nome tecnico repository/progetto rimane per ora `Clipper`; non rinominare automaticamente bundle identifiers, target Xcode, package Python o servizi di persistenza. La nuova AppIcon deve provenire dal master A originale, con provenienza verificata, e superare `actool`/build clean-room. Nessun commit, remote o push autorizzato.

## Stato di verifica e decisioni aperte

- **OWNER DECIDED:** repository unica e pubblica, riordino, **MIT per codice originale**, **nuova AppIcon originale**, **clean genesis pubblico con preservazione privata della storia iOS**. Riuso del remote esistente era una preferenza, ma R01 non ne ha individuato uno nei nomi esaminati; prima del publish verificare target effettivo.
- **AGENT REPORTED / NOT INDEPENDENTLY RERUN:** repository locale iOS senza remote, un commit, stato dirty (5 tracked/66 untracked), root non Git; audit privacy e segreti solo parziale.
- **R03 AGENT REPORTED:** CLI sintetica in uv PASS, clean-room asset catalog FAIL per 46 PNG assenti, docs candidate non autorevoli, scanner dedicato NOT RUN, simulatore UNAVAILABLE. Verifica indipendente rispetto a Infra/Git, non rieseguita dal supervisore.
- **R04 AGENT REPORTED:** 58 staged/0 commit, documenti e CLI portati e testati, scanner `infisical scan --no-git` con 0 detection, `actool` clean-room FAIL per asset PNG mancanti; nessuna verifica indipendente post-R04.
- **R08 INDEPENDENT QA PASS:** 39/39 regressioni e 28/28 fault injection indipendenti PASS; quattro finding R07 VERIFIED CLOSED. Il supervisore accetta la chiusura del gate CLI sulla base del QA, senza rieseguire comandi. Scan staged PASS; history scan NON APPLICABILE con `main` unborn. La release resta bloccata da iconografia/licenza/identità e verifiche iOS/futura history.
- **NOT VERIFIED / STILL OPEN:** corretta intestazione copyright della LICENSE MIT, approvazione grafica e provenienza dell'icona definitiva, clean-room iOS funzionante, identità GitHub noreply, nome/owner remoto, pubblicabilità della futura history/index, esito di publish. **La scelta MIT/AppIcon originale/clean genesis è APPROVED**, non da decidere nuovamente.
- **R02 AGENT REPORTED:** snapshot privato, candidate staging, test CLI e compilazione Xcode; il supervisore non ha ripetuto comandi. Questi sono passi di preparazione locale, non pubblicazione.
- **NOT EXECUTED:** commit pubblico/candidate, push, rename GitHub, cambio visibilità, rotazione credenziali o modifica del prodotto live.

## Riferimenti

- [STATUS](../STATUS.md)
- [ROADMAP](../ROADMAP.md)
- [ARCHITECTURE](../ARCHITECTURE.md)
- [Piano di ricerca](../research/REUSE-ASSESSMENT.md)
- Convenzioni: `workspace privato dell'owner`, `project-structure.md`, `security.md`, `documentation.md`, `agent-protocol.md`, `agent-orchestration.md`.

Quando la strategia operativa sarà confermata dopo l'audit, aggiornare questi documenti con il layout reale e l'esito. Eventuali decisioni contrarie all'architettura di repository unica richiedono un nuovo ADR, non una riscrittura retroattiva di questo.
