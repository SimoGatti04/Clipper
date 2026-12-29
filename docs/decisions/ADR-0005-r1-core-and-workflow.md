# ADR-0005 — R1 Core locale e flusso affidabile

- **Stato:** approvato dal proprietario per lo stage 0 il 2026-11-18.
- **Ambito:** architettura e requisiti funzionali target R1; non prova di implementazione o rilascio.
- **Implementazione:** non iniziata da questa decisione.
- **Relazione:** dettaglia le scelte tecniche che ADR-0004 lasciava aperte al 2026-11-09; ADR-0004 continua a definire perimetro e sequenza prodotto.

## Decisione

### Architettura e autorità dei dati

- Riutilizzare il package Python e `uv` già presenti. R1 usa un Core Python modulare invocato one-shot dalla CLI, in-process; niente daemon, servizio backend o container.
- Il Core è l'unico proprietario delle scritture applicative. Stato durevole in SQLite sotto la standard Application Support directory di macOS.
- F1 (acquisizione) precede F2 (organizzazione); iOS resta post-R1.

### Sorgenti, identità e scansione (F1)

- Mac mini legge direttamente video e screenshot dall'SSD; originali mai modificati o eliminati. Niente copie preventive integrali; remux MOV→MP4 solo se necessario, con scratch limitato/configurabile e ripulito dopo uso sicuro.
- Ogni sorgente è identificata da un ID stabile del volume. Un volume assente/disconnesso non significa cancellazione; il lavoro resta sospeso e riprende quando la sorgente ritorna.
- Scansione ricorsiva di file ordinari, file e directory hidden o temporanei esclusi per default; regole include esplicite possono includerli; non seguire symlink fuori dalla root e non consentire root sovrapposte. Fingerprint economici in scansione; hash completo quando il file è nuovo, cambiato, spostato o incerto.
- Il modello persistente distingue sorgente e occorrenze locali, contenuto canonico esatto (hash completo), media logico, derivati MOV→MP4 verificati e ID remoto Fireshare. Più occorrenze dello stesso contenuto possono riferirsi al medesimo media; contenuto mutato conserva la versione precedente e richiede revisione. Nessuna fusione fuzzy automatica.
- Per ogni sorgente l'utente sceglie baseline iniziale senza importare l'esistente, oppure import storico completo. Backfill successivo solo esplicito; riconciliare prima con Fireshare per non ricaricare contenuti già presenti.
- Trasferimenti sequenziali e journal durevole. HTTP 201, indicizzazione e read-back dei metadati sono stati distinti. Esito remoto incerto richiede riconciliazione prima di ogni retry; mai assumere successo né ripetere alla cieca. Fireshare non disponibile all'avvio blocca le scritture.

### Stato e migrazione (F1/F2)

SQLite conserva identità sorgente, hash/contenuti, occorrenze, derivazioni verificate, riferimenti remoti, stati F1 e F2 indipendenti e provenienza di metadati, regole e revisioni.
La migrazione automatica convalida e riconcilia il `processed.json` legacy e il journal JSON di upload; i record legacy non sono attendibili finché non verificati localmente e a distanza. Ambiguità resta pending per verifica. Backup temporanei solo per migrazione e rimossi dopo recupero e verifica sicuri.

### Interfaccia e organizzazione (F2)

- Comando CLI nudo apre un menu interattivo; comandi espliciti `run`, `plan` (sola lettura), `reconcile` (riconciliazione remota completa), `status` e `config`. In non-TTY nessun prompt bloccante; output `--json` versionato e stabile.
- Evidenze per gioco/metadati ordinate per affidabilità: percorsi/regole attendibili, dati remoti, visione opzionale e input utente. Titoli tramite template; data marcata verificata, stimata o sconosciuta. Gioco ignoto resta non categorizzato.
- Revisione singola e batch con conferma esplicita e anteprime media native macOS. Nessun raggruppamento implicito o apprendimento automatico di regole.

### Privacy e sicurezza operativa

Nuovi upload privati/non elencati per impostazione iniziale, verificando configurazione e semantica effettiva del server; mai rendere pubblici contenuti non verificati e non alterare silenziosamente la visibilità esistente. Fireshare supporta immagini, ma la configurazione dell'istanza non è qui verificata. Credenziali in Keychain; log minimi e redatti. Nessun pairing automatico.

## Accettazione del disegno

La futura implementazione deve dimostrare persistenza e ripresa dopo riavvio/disconnessione, nessuna cancellazione di originali, idempotenza/deduplica, migrazione fail-closed dei dati legacy, distinzione tra ricevuto/indicizzato/verificato, review esplicita dei cambi di contenuto e assenza di prompt bloccanti non-interattivi. Questo ADR non autorizza accesso a servizi/media reali né modifica di produzione.

## Decisioni precedenti e ricerca

- [ADR-0004 — Pipeline-first verso R1](ADR-0004-pipeline-first-release.md) approva perimetro/sequenza; le sue scelte tecniche marcate aperte il 2026-11-09 sono superate da questo ADR.
- I dossier [R1 Components](../research/R1-PIPELINE-COMPONENTS.md), [F1 Deep Dive](../research/F1-ACQUISITION-DEEP-DIVE.md) e [Firesync macOS](../research/F1-FIRESYNC-MACOS-FEASIBILITY.md) conservano evidenze e proposte di ricerca, non prevalgono sulle decisioni qui registrate.
- I dettagli di implementazione non fissati qui restano responsabilità di sviluppo entro questi vincoli; nuove scelte di prodotto o variazioni degli invarianti richiedono approvazione del proprietario.
