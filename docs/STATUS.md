# Clipper — Stato

**Ultimo aggiornamento:** 2026-10-30. **Ambito:** monorepo pubblica [SimoGatti04/Clipper](https://github.com/SimoGatti04/Clipper), release dei soli sorgenti sotto licenza MIT.

## Stato della pubblicazione

- **R08 CLI QA:** PASS sulle regressioni sintetiche; 39/39 test e 28/28 fault injection riferiti dal QA indipendente. R09-A/R09-B hanno rieseguito i 39 test sul solo export staged.
- **R09-A packaging:** preparati package Python, console script, documentazione, notices e `.gitignore`; le verifiche successive sono confluite nella release source-only.
- **R09-B AppIcon:** **COMPLETE e PUBBLICATO**. Master SVG e PNG originali «Clip Stack» integrati; `actool`, build Xcode non firmata e test iOS tecnici PASS da export staged. I 46 PNG legacy non sono stati pubblicati.
- **R09-C diritti e metadata:** **COMPLETE**. `LICENSE` MIT per codice e icona originali, provenance e notices, metadata Python; 39/39 test CLI, packaging/install, build-for-testing, test iOS e scan staged PASS su export dei 69 file.
- **R09-QA:** **RELEASE CONTENT QA PASS (source-only)**; la ripetizione indipendente di packaging/Xcode è stata limitata dall'ambiente, mentre le prove R09-C erano PASS.
- **R10 Clean Genesis:** **COMPLETE**. Primo commit root `581a5a941bb4a88345d2f5b6818a47b3ce767de5`, 69 file; scansione Infisical di history e metadati del commit PASS, zero finding.
- **R11 pubblicazione:** **PUBLISHED / VERIFIED**. `main` pubblicato su GitHub con push normale non forzato; commit iniziale e tree controllati sul remoto. **M4 — pubblicazione dei sorgenti: CHIUSO**.
- **Post-pubblicazione:** documenti pubblici riallineati tramite commit successivo, senza alterare il Clean Genesis né codice, grafica e licenze.

## Verifiche disponibili

- test Python sintetici, senza Fireshare, Jellyfin, IGDB, SteamGridDB, Ollama o media reali;
- import e installazione del pacchetto `clipper` in un ambiente pulito;
- build sdist/wheel e controllo dei metadata di licenza;
- build Xcode non firmata dall'export staged con AppIcon «Clip Stack»: PASS; `Assets.car`, `CFBundleIcons` e `CFBundleDisplayName = Clip Stack` presenti; test iOS PASS su iPhone 18 Pro (4 test ID, 7 esecuzioni, 0 failure);
- scansione Infisical dei file staged (R09) e della storia Git/metadati del commit root (R10): **PASS**, zero finding.

## Limiti e prossime attività

- **Repository:** sorgenti pubblicati sotto MIT; storia originale iOS e dati personali/locali esclusi dal root commit pubblico. L'indirizzo email dell'autore nei metadati Git è stato espressamente approvato dal proprietario.
- **Ricerca reuse-first:** mappa Fireshare/Firesync e alternative OSS R-01…R-18 in fase di discovery; compatibilità con la versione del server realmente installata ancora da verificare.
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

## P0 Fireshare 1.9.0 — tranche implementativa 2 (2026-11-07)

- **PASS (contratti verificati nel tag upstream v1.9.0):** `upload.py` usa `checkSum` come nome dei file chunk temporanei; `202` significa che i chunk non sono ancora tutti presenti, mentre la route assembla il file, controlla i duplicati, avvia `scan-video` e solo poi restituisce `201`. Il 409 di duplicato contiene `video_id`. `Video.json()` serializza `video_id`, `path`, `recorded_at` e `info`; il GET `/api/video/details/<id>` è lo stesso endpoint supportato per PUT. Il GET `/api/videos/<id>/game` è disponibile per la verifica del collegamento. Riferimenti: [upload.py](https://github.com/fireshare-app/fireshare/blob/v1.9.0/app/server/fireshare/api/upload.py), [models.py](https://github.com/fireshare-app/fireshare/blob/v1.9.0/app/server/fireshare/models.py), [video.py](https://github.com/fireshare-app/fireshare/blob/v1.9.0/app/server/fireshare/api/video.py), [game.py](https://github.com/fireshare-app/fireshare/blob/v1.9.0/app/server/fireshare/api/game.py). L’identità resta `xxh3_128` sui primi 16 MiB effettivamente caricati.
- **PASS (implementato):** journal JSON atomico accanto al ledger locale con stati `pending` → `accepted` → `finalized`, identità vincolata a hash, nome, dimensione e parametri richiesti; intent persistito prima del primo POST. Retry/reprocess con journal preesistente esegue solo GET details e non re-invia upload; entry finalized identiche restano finalized e verificano il remoto senza transizione regressiva, mentre una nuova identità usa una nuova entry e non riutilizza quella finalized: il 200 deve contenere il `video_id` atteso; 404, errore rete, risposta incompleta o persistenza fallita restano `partial`/fail-closed. Il `checkSum` chunk è ora UUID per transazione, non il digest di prefisso. `processed.json` fa merge sotto lock multiprocesso e replace atomico. Remux MP4 temporaneo rimosso in `finally`.
- **PASS (verifica locale, tranche precedente):** suite completa 83 test + 14 subtest; test P0 mirati 44 test + 4 subtest. **PASS (fix finding B):** test protocollo 36 test + 4 subtest includono rerun finalized idempotente e cambio byte fail-closed; suite completa 85 test + 14 subtest. compilazione Python, CLI `--help`, dry-run su inbox sintetica vuota e `git diff --check`.
- **BLOCKED / prossima tranche:** un `pending` con GET details 404 resta bloccato in sicurezza perché in questa tranche non è stato verificato un endpoint Fireshare per interrogare lo stato dei chunk o distinguere scansione asincrona da upload non ricevuto; nessun retry automatico. La paginazione/completezza del catalogo `/api/videos` non è verificata. Read-back title/data e game ID è implementato sui GET documentati, ma servono fixture upstream verificate per tutte le varianti/assenze della risposta prima dell’approvazione finale. Non dichiarare P0 completo; non cancellare manualmente journal/ledger per forzare retry senza riconciliazione.

- **Finding revisione A — falso positivo:** GET `/api/videos/<id>/game` è previsto dal tag upstream v1.9.0 e il client confronta il campo `id`; nessuna modifica al codice necessaria. Resta gate non live: validazione sul server installato non eseguita.
- **Gate aperti:** nessun test live o accesso a servizi/media reali; revisione indipendente successiva resta necessaria.

## Fireshare live smoke runner (2026-11-08)

- **PASS (implementazione offline):** runner dedicato `cli/tools/fireshare_live_smoke.py`, dry-run senza rete per default, host allowlist fissata, TLS standard, staging/journal atomici sotto `.private`, intento persistito prima dell'unica invocazione upload, cleanup/recovery solo GET/DELETE e nessuna possibilità di re-upload nella modalità recovery.
- **PASS (test sintetici mirati):** happy path accepted/indexed/metadata/rerun senza chunk duplicati/cleanup, timeout con comparsa ritardata, collisione ID, auth 401, GET 403/500, permessi non dichiarati, DELETE rifiutata con recovery conservata, recovery delete-only con identity check e dry-run offline.
- **NOT RUN:** nessuna richiesta live, login, upload o DELETE in questa tranche. Il contratto esatto dei flag permessi ammessi dal runner va confrontato in review con la risposta upstream/installata; schema sconosciuto fallisce chiuso. L'assenza post-delete è verificata solo su un numero limitato di GET: non garantisce che elaborazioni asincrone tardive non facciano riapparire un artefatto.
- **Gate:** revisione indipendente del runner prima di qualunque uso live. Non dichiarare smoke reale completato.

- **Diagnostica runner (2026-11-08):** aggiunti stage/error_code sanificati (`config_read`, `video_generation`, `hash`, `client_login`, `authenticated_permission_check`, `preupload_absence_check`, `journal_recorded`, `upload_attempt_started`) e fail-closed su versione esplicitamente incompatibile. Verifica offline: **16 test + 2 sottocasi PASS**, inclusa generazione ffmpeg sintetica quando disponibile, redazione di valori/exception string, cleanup staging e journal conservato su residuo incerto; `--help`, dry-run, `git diff --check` PASS. Il precedente `PREFLIGHT_FAILED` resta non diagnosticabile retroattivamente. **NO LIVE / NO UPLOAD** in questa correzione.

- **Permission schema (2026-11-08):** finding riprodotto: il runner attendeva flag top-level non previsti dal Fireshare v1.9.0. Contratto upstream taggato e una sessione autenticata read-only confermano `authenticated`, `admin`, `permissions`; fix e fixture offline adeguati, admin interpretato secondo bypass dei controlli di route upstream. Test runner **21 PASS + 9 sottocasi**, `--help`, dry-run offline e `git diff --check` PASS. Una sola sessione read-only autenticata (login e GET auth, entrambi HTTP 200) ha confermato `authenticated=true`, `admin=true` e permessi whitelisted upload/delete; nessun dato identitario registrato. **NO MEDIA UPLOAD / NO DELETE**; revisione indipendente richiesta prima di qualsiasi nuovo smoke live.


## P0 Fireshare 1.9.0 — chiusura smoke controllato (2026-11-09)

- **PASS LIVE (risultato comunicato dall’owner):** singolo smoke sintetico completato con HTTP 201, video indicizzato e ID coerente; read-back titolo/data verificato; rerun finalized verificato senza nuovo POST chunk; cleanup `bounded_absence_verified`; staging rimosso. Il JSON riportato era `result=PASS`, `client_status=ok`, `metadata_verified=true`, `rerun_no_upload=true`. Nessun identificativo video, dato utente o credenziale è registrato.
- **Perimetro:** un solo video sintetico; nessuna scansione o modifica di clip utente. Collegamento gioco intenzionalmente saltato. Il cleanup dimostra assenza nelle verifiche GET limitate, non esclude in assoluto una ricomparsa molto tardiva da elaborazione asincrona.
- **PASS OFFLINE (separato dal live):** test sintetici mirati del runner e del client hanno coperto upload/journal/recovery e il contratto data/ora. Il test mirato dopo il fix UTC/naive è 3/3 PASS; non è stata rieseguita la suite completa in questa chiusura.
- **Stato:** P0 di compatibilità/integrità Fireshare 1.9.0 e smoke controllato **CHIUSI; pronto per handoff**. Non è una release/deploy e non autorizza ulteriori test live. Restano limiti non bloccanti per questo P0: stato dei chunk dopo 404 ambiguo e completezza/paginazione del catalogo `/api/videos` non dimostrati; restano nella ricerca C1 e non autorizzano retry distruttivi.
