# ADR-0003 — Licenza MIT, AppIcon originale e clean genesis pubblico

- **Stato:** ACCEPTED
- **Data:** 2026-10-29
- **Decisione:** approvata esplicitamente dal proprietario nella conversazione del 2026-10-29
- **Ambito:** pubblicazione della monorepo Clipper (CLI Python, app iOS/iPadOS e documentazione)
- **Dipende da:** [ADR-0001 — Reuse-first](ADR-0001-reuse-first.md), [ADR-0002 — Repository pubblica unica](ADR-0002-public-unified-repository.md), QA R08
- **Esecuzione:** MIT per codice originale e icona A «Clip Stack», titolare **Simone Gatti**, clean genesis APPROVED. R09-B e R09-C COMPLETE nella candidate privata; LICENSE e metadata applicati. Nessun commit o push autorizzato.

## Decisioni del proprietario

### 1. Licenza MIT per il codice originale Clipper

**APPROVED:** pubblicare il **codice originale di Clipper** sotto licenza **MIT**. Il proprietario ha confermato **Simone Gatti** come titolare e l'intestazione `Copyright (c) 2026 Simone Gatti`. La verifica dei sorgenti e della storia iOS disponibile non ha rilevato contributori o diritti di terzi da attribuire separatamente.

- La `LICENSE` MIT canonica è stata aggiunta in R09-C con l'intestazione confermata; eventuali diritti di terzi restano esclusi e separati.
- I componenti di terzi, librerie, immagini, marchi, eventuali asset e modelli hanno le **proprie licenze e diritti**; MIT non conferisce automaticamente diritti su ciò che Clipper non possiede.
- Raccogliere notice/attribuzioni necessarie e distinguere l'integrazione tramite API da copia o vendoring di codice di terzi. Non incorporare automaticamente sorgenti copyleft di Fireshare/Firesync.
- Non qualificare un componente come redistribuibile senza prova della licenza/provenienza.

### 2. Nuova icona originale per l'app iOS

**APPROVED:** sostituire i 46 PNG AppIcon attuali, privi di diritti ridistribuibili dimostrati, con una **nuova icona originale** progettata per Clipper.

- La **strategia di sostituzione è approvata** e il proprietario ha successivamente **approvato visivamente A — Clip Stack** il 2026-10-29, scegliendo anche il nome «Clip Stack». R09-B ha integrato e testato la grafica; R09-C ha applicato la licenza MIT all'asset originale.
- Il ruolo Design/iOS deve presentare al proprietario alternative grafiche originali, senza riferimenti a marchi, screenshot di giochi, poster, loghi o asset di terzi non autorizzati.
- **Approvazione visiva ricevuta per A «Clip Stack»:** produrre ora gli asset conformi a `Assets.xcassets` e `Contents.json` dal master originale A, verificandone prima `PROVENANCE.md` e fedeltà all'immagine approvata; rimuovere i riferimenti ai 46 file privati nel tree pubblicabile senza alterare l'originale conservato.
- Una singola sorgente 1024×1024 può essere sufficiente solo se **verificata** rispetto alla configurazione reale di Xcode; non dichiarare la build autosufficiente senza `actool` e `xcodebuild` dai soli file staged.
- Mantenere preservati privatamente i vecchi asset senza introdurli nella candidate pubblicabile o eliminarli dalla fonte storica.

### 3. Cronologia Git pubblica con clean genesis

**APPROVED:** nuova cronologia pubblica sanificata, iniziando da un unico commit iniziale del candidato quando sarà stato approvato un task specifico; **la repository iOS originale e tutta la sua storia rimangono conservate privatamente**, insieme a snapshot/checkpoint.

- Non importare il commit originale iOS con path `xcuserdata` e metadati personali nella storia destinata al pubblico.
- La candidate deve restare `main` **unborn** durante R09: non creare commit né configurare un remote prima del gate previsto.
- Prima del primo commit, usare soltanto una **identità autore/committer pubblicabile effettivamente confermata** dal proprietario; preferire l'indirizzo GitHub `noreply` realmente verificato, **non inventarlo**.
- Prima di creare/pubblicare la nuova storia, verificare composizione e diritti dei file staged, sanitizzazione, scanner locale, e backup della cronologia privata. **Dopo** il primo commit locale autorizzato, eseguire controllo di commit e intera storia candidata, poi subordinare ogni push a una distinta autorizzazione esplicita.
- Nuova storia pubblica non significa perdita dell'origine: annotare la provenienza in documentazione pubblicabile **senza rivelare identità o percorsi privati**.

## Ambito già approvato e limiti delle autorizzazioni

È approvato **avviare R09 per preparare la candidate privata**: configurazione della licenza MIT sulla base di ownership verificata, documentazione e notice, preparazione del flusso grafico e packaging/test non distruttivi. Non è necessario un nuovo voto per la scelta tra MIT/Apache-2.0 o clean genesis.

Restano da ottenere:

- **Approvazione visiva e licenza grafica: ACQUISITE / APPLICATE** per A «Clip Stack»; master, provenienza, asset Xcode e build sono stati verificati. La MIT copre SVG e PNG originali, non i 46 legacy.
- **Dati copyright: VERIFICATI E APPLICATI** (`Simone Gatti`, `Copyright (c) 2026 Simone Gatti`). Resta separata l'identità Git pubblica/noreply da approvare.
- **Owner e nome della repository GitHub** e possibile target esistente: non ancora definiti.
- **Autorizzazione specifica per il primo commit locale**, successiva a R09 e a controlli di pubblicabilità.
- **Autorizzazione specifica per creare/configurare il remote e pubblicare**, solo dopo QA e scan della storia.

**La conferma di queste tre scelte non è consenso implicito a creare una repository GitHub, fare push, ruotare credenziali, sostituire grafiche senza revisione, cancellare snapshot o modificare Fireshare.**

## Processo approvato

1. **R09-A — Preparazione privata Infra/Git:** controllare la candidate R08, aggiungere MIT dopo verifica di titolarità, notice e packaging, ripetere controlli CLI senza riaprire QA transazionale, inventariare riferimenti grafici e lasciare AppIcon in attesa del design. Nessun commit.
2. **R09-D — Design/iOS: COMPLETED.** Presentati tre concept originali; il proprietario ha scelto **A — Clip Stack**, incluse grafica e nome.
3. **R09-B — Integrazione della proposta A approvata: COMPLETE in privato.** Usare il master originale A, eliminare la dipendenza dai 46 PNG originali nel tree pubblicabile; applicare `Clip Stack` come **nome visualizzato agli utenti** senza rinominare per inerzia repository `Clipper`, target o bundle ID. `actool`, build iOS, test iOS e test CLI sono stati eseguiti da clean export staged; i test iOS sono PASS su iPhone 18 Pro, ma restano placeholder.
4. **R09-C — diritti e metadata: COMPLETE in privato.** LICENSE, provenance, notices e packaging aggiornati; verifica dei diritti preesistenti completata; nessun commit o push.
5. **Gate di release successivo:** QA indipendente del candidate, poi primo commit locale e scan dell'intera history **solo con autorizzazione dedicata**; pubblicazione GitHub in task separato e autorizzato.

## Motivazione e conseguenze

- MIT favorisce il riuso del codice originale Clipper senza moltiplicare obblighi sulla stessa base, ma richiede verifica di ownership e rispetto delle licenze di terzi.
- Una nuova icona originale elimina l'incertezza sulla provenienza dei 46 PNG e rende possibile una build pubblica riproducibile, una volta approvata e correttamente integrata.
- Clean genesis permette di pubblicare senza esporre incidentalmente il commit iOS con metadati personali, preservando privatamente la cronologia storica.

## Verifica di stato al momento dell'ADR

- R08: **QA TARGETED PASS** per CLI, **39/39** regressioni e **28/28** test indipendenti riferiti dall'agente.
- Candidate: `main` unborn, 61 staged, zero remote secondo R08.
- Build Xcode solo da file staged: ancora bloccata dai riferimenti a 46 PNG non versionati; da risolvere in R09.
- Nessuna icona finale, LICENSE, commit o push creati **dall'attività che documenta questa decisione**.

## Aggiornamento R09-D — proposta grafica, non approvazione

Il designer ha riferito tre concept originali per l'AppIcon: **A Clip Stack** (schede e play blu), **B Moment Frame** (cornice/mirino e scintilla, scuro/caldo), **C Timeline** (segmenti e playhead). I master, le anteprime a 60 px e `PROVENANCE.md` sono stati conservati in area privata esterna al candidato, secondo l'agente. Revisione della consegna.

La preferenza non vincolante del designer era A. **Aggiornamento successivo:** il proprietario ha condiviso in chat le tre immagini raster e ha scelto esplicitamente **«A sia per nome che per icona»**. La **terza immagine, concept-a-clip-stack.png**, è la grafica approvata: fondo blu, schede sovrapposte, play al centro. **Nome dell'app per l'utente: «Clip Stack»**, mentre il repository/progetto tecnico resta `Clipper` salvo diversa istruzione; non modificare bundle ID o riferimenti persistenti per inerzia. Il master vettoriale e `PROVENANCE.md` sono stati verificati dall'agente esecutore; l'asset è stato integrato nella candidate privata con provenienza pubblicabile. **R09-B è COMPLETE** in privato; nessun commit o push.

## Aggiornamento R09-C — licenza applicata

- Aggiunta `LICENSE` MIT canonica con `Copyright (c) 2026 Simone Gatti`.
- `PROVENANCE.md` e `THIRD_PARTY_NOTICES.md` dichiarano la MIT per SVG e PNG originali A «Clip Stack», escludendo i 46 PNG legacy e i componenti di terzi.
- `README.md` e `pyproject.toml` riportano la licenza e includono i license file nella distribuzione.
- Verifica disponibile: nessun copyright/contributo di terzi rilevato nei file e nella storia iOS locale; nessun codice vendorizzato.
- Restano aperti soltanto identità Git pubblica, repository target, autorizzazioni al commit/history scan e al push.

## Riferimenti

- CLIPPER-R09 — task di preparazione
- CLIPPER-R09-B — integrazione grafica e nome «Clip Stack»
- CLIPPER-R09-C — LICENSE MIT, diritti dell'icona e metadata di rilascio
- [Stato Clipper](../STATUS.md)
- [Roadmap](../ROADMAP.md)
- [Ricerca reuse-first](../research/REUSE-ASSESSMENT.md)
