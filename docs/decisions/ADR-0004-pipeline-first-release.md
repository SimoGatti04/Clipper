# ADR-0004 — Percorso pipeline-first verso R1

- **Stato:** approvato dal proprietario il 2026-11-09 per perimetro prodotto e sequenza macro.
- **Nota successiva:** le aperture di design tecnico del 2026-11-09 sono state risolte dallo [stage-0 R1 in ADR-0005](ADR-0005-r1-core-and-workflow.md), approvato il 2026-11-18. R1 resta non implementato.

## Contesto

Dopo la baseline source-only M4, il proprietario ha scelto di dare priorità al percorso verso Fireshare prima dell'app iOS. La ricerca deve precedere la selezione di componenti e le decisioni tecniche, in coerenza con [ADR-0001 — Reuse-first](ADR-0001-reuse-first.md), la monorepo MIT e la pubblicazione source-only esistenti.

## Decisione approvata

1. **F1:** percorso di acquisizione affidabile anche quando fonti quali NAS, SSD esterni o altri dispositivi non sono sempre raggiungibili.
2. **F2:** organizzazione automatica delle clip e riconoscimento del gioco da possibili indizi quali nome file, video, screenshot o altri; obiettivi di prodotto includono titolo/data/associazione gioco Fireshare e correzione manuale dei casi incerti.
3. Ricerca approfondita e scelta con il proprietario su componenti nuovi di Fireshare, servizi collegati e altro OSS. Un eventuale client CLI, dashboard o app è valutato solo se necessario, dopo la ricerca e senza scelta anticipata.
4. **R1** è il primo rilascio dopo che F1 e F2 sono entrambe funzionanti secondo criteri da concordare.
5. iOS è rinviato a dopo R1; successivamente, l'app che comunica col servizio rilasciato e le funzionalità avanzate possono essere esplorate in parallelo. Le funzioni avanzate richiedono discussione prima di iniziare.

Limitatamente al proprio ambito, ADR-0004 non seleziona componenti o architettura e non approva modifiche al server: registra la decisione di prodotto e sequenza del 2026-11-09. Le decisioni architetturali di stage 0 sono state aggiunte successivamente in ADR-0005.

## Conseguenze e vincoli

- F1 precede F2; ricerca e documentazione precedono le decisioni d'implementazione.
- Il confine R1 è il completamento congiunto di F1 e F2, non una data o un impegno tecnico.
- Restano validi reuse-first, monorepo e licenza MIT/source-only. Componenti o processi GPL richiedono valutazione di licenza e separazione prima di qualsiasi adozione.
- La decisione prodotto richiede di distinguere fonti temporaneamente indisponibili da cancellazioni e di non eliminare automaticamente originali; i flussi tecnici sono definiti successivamente in ADR-0005.
- Nessun accesso a servizi reali, upload o operazione distruttiva è autorizzato da questo ADR.

## Topologia iniziale e vincoli di ingest — USER DECIDED 2026-11-09

- Nella pipeline iniziale il Mac mini legge direttamente dall’SSD durante l’import; l’SSD resta collegato per tutta la lavorazione. Non si prevede una copia preventiva integrale dei video originali sul disco interno per poter continuare dopo lo scollegamento.
- Se l’SSD si scollega, il lavoro relativo alla sorgente si sospende/resta pending e può riprendere quando ricompare; stato persistente, nessuna eliminazione automatica e riconciliazione per evitare doppioni sono requisiti di comportamento da tradurre in criteri verificabili.
- Il nodo iniziale è il Mac mini; non è richiesto un agente residente/distribuito nella prima release. In futuro, dispositivi potranno usare un client messo a disposizione come parte della soluzione per selezionare una sorgente e inviare clip al server. “Fornito” non significa necessariamente sviluppato da zero: la ricerca dovrà valutare riuso di client OSS/ufficiali, adattamento/wrapper e, solo se manca un’alternativa adeguata, sviluppo custom. Soluzione, implementazione e topologia server (Fireshare diretto o intermediario Clipper) dipendono dalle componenti selezionate dopo ricerca e dalle fasi precedenti; nessun client distribuito è richiesto nella pipeline iniziale Mac mini.
- NAS e altre sorgenti sono requisiti futuri da esplorare, non sorgenti attuali confermate. L’ingest automatico da SSD rimovibile non promette autonomia mentre l’SSD è scollegato: sospensione e ripresa sono accettate.
- La preferenza contro lo staging riguarda copie integrali preventive degli originali; non afferma “zero scratch files”. Eventuali file derivati necessari a remux/transcode vanno verificati e discussi.

Per ogni sorgente configurata, l’utente potrà scegliere esplicitamente: (a) importare anche lo storico, con verifica/deduplica remota non distruttiva; oppure (b) registrare una baseline senza importare l’esistente e acquisire solo i nuovi file osservati dopo l’attivazione. La scelta è per-sorgente; nessun default o interfaccia è deciso. Assenza del mount non equivale a delete; originali non eliminati automaticamente; journal e deduplica sono vincoli di accettazione proposti. Un successivo cambio modalità o backfill ulteriore resta aperto.

Al 2026-11-09 questi vincoli lasciavano aperti protocollo, componenti, server Fireshare vs servizio Clipper, SDK, sistemi operativi e forma del client. Il disegno approvato successivamente è in ADR-0005.

## Scelte aperte

Restano aperti: (1) come gestire una richiesta successiva di cambiare modalità o avviare un backfill ulteriore per una sorgente già configurata; (2) se eventuali output temporanei di remux/transcode richiedano spazio locale e quale comportamento concordare. Le precedenti aperture sono supersedute dalle decisioni di ADR-0005; non costituiscono più una richiesta di scelta prima di iniziare l’implementazione entro il perimetro approvato. La ricerca iniziale è in [R1 — Pipeline components](../research/R1-PIPELINE-COMPONENTS.md).

## Riferimenti

- [ADR-0001 — Reuse-first](ADR-0001-reuse-first.md)
- [ADR-0002 — Repository pubblica unificata](ADR-0002-public-unified-repository.md)
- [ADR-0003 — Scelte di pubblicazione](ADR-0003-public-release-choices.md)
- [ADR-0005 — R1 Core locale e flusso affidabile](ADR-0005-r1-core-and-workflow.md)
