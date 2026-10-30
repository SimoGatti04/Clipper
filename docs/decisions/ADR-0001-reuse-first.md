# ADR-0001 — Reuse-first per Clipper

- **Stato:** ACCEPTED
- **Data:** 2026-10-28
- **Decisione:** confermata dal proprietario del progetto
- **Ambito:** CLI Python, app iOS, integrazioni e funzionalità future di Clipper
- **Tipo:** principio architetturale e criterio di scelta, non approvazione automatica di singole dipendenze

## Contesto

Clipper combina ingestione e classificazione di clip videoludiche, integrazione con Fireshare e un client iOS. Parte delle funzionalità risulta già implementata da Fireshare, da progetti ufficiali collegati o da software pubblico esistente. Riscriverle autonomamente creerebbe duplicazione, difetti, manutenzione e incompatibilità evitabili.

Le convenzioni del workspace in `development-environment/docs/engineering/technology.md`, `principles.md`, `feasibility.md` e `agent-protocol.md` già richiedono di cercare opportunità di riuso prima di costruire capacità non banali. Questa decisione esplicita e rafforza tale orientamento per Clipper.

## Decisione

**Prima di progettare o implementare una funzionalità non banale, ricercare, comprendere e valutare ciò che esiste già. Se una soluzione esistente soddisfa bene il bisogno ed è integrabile e sostenibile, preferirla a una nuova implementazione.**

Ordine di indagine, adattabile quando il caso concreto lo giustifica:

1. **Clipper e workspace:** verificare codice già presente, altri componenti condivisibili e comportamento effettivo.
2. **Fireshare:** privilegiare capacità native, API ufficiali e contratti supportati del server, evitando duplicazioni di responsabilità.
3. **Ecosistema ufficiale Fireshare:** valutare Firesync e altri componenti ufficiali, con attenzione a piattaforme, compatibilità, manutenzione e licenze.
4. **Software pubblico esterno:** cercare librerie, componenti, strumenti e progetti open source gratuiti e solidi, anche non collegati a Fireshare.
5. **Adattamento minimo:** integrare via API, configurazione, libreria o wrapper; contribuire upstream se utile. Fork o vendoring solo se il beneficio supera l'onere di manutenzione.
6. **Sviluppo specifico:** implementare ciò che rimane realmente scoperto, quando l'alternativa non esiste, non è adatta o comporta un costo/rischio complessivo peggiore.

L'ordine è una **priorità di esplorazione**, non una scelta obbligatoria del primo candidato trovato. Una soluzione ufficiale incompatibile o inaffidabile non va adottata per principio; un componente esterno mantenuto può risultare preferibile.

Per ogni funzionalità distinguere tre decisioni indipendenti:

- **Necessità:** vogliamo davvero quella capacità?
- **Esperienza/prodotto:** il comportamento già disponibile corrisponde a ciò che desideriamo o va modificato?
- **Implementazione:** riutilizzare, integrare/adattare, sostituire codice esistente, sviluppare la sola parte mancante, rinviare o scartare?

**Non sviluppare una funzionalità prima di avere chiarito il bisogno e verificato le alternative rilevanti.** Per modifiche minime e reversibili la valutazione può essere breve; per scelte fondamentali serve ricerca e, se necessario, una prova mirata.

## Criteri di adozione

Valutare in proporzione al rischio:

- copertura del caso d'uso, qualità reale ed esperienza utente;
- compatibilità con la versione **effettivamente installata** di Fireshare, con macOS/iOS, formati e API;
- manutenzione, release, test, problemi aperti, provenienza e sicurezza;
- condizioni di licenza, distribuzione e dipendenze transitive;
- gratuità effettiva e assenza di vincoli economici inattesi; costo operativo, compute e manutenzione;
- affidabilità, comportamento su errori/retry, ripresa, dati, privacy e sicurezza delle credenziali;
- integrazione, reversibilità, rischio di lock-in e facilità di aggiornamento/rollback.

**Gratuito non equivale automaticamente a open source, né a uso/redistribuzione senza condizioni.** Verificare la licenza concreta e la compatibilità con l'uso previsto, soprattutto per copia di sorgenti, fork, distribuzione iOS o componenti copyleft. Preferire l'integrazione mediante contratti supportati quando risolve il problema senza incorporare codice di terzi.

## Confini di responsabilità

- **Fireshare** rimane il primo candidato per gestione di video, account, storage, upload, metadata, giochi, tag, cartelle, poster, riproduzione e condivisione quando il server offre già tali funzioni.
- **Clipper** dovrebbe aggiungere solo la logica specifica non coperta adeguatamente: interpretazione delle clip, automatismi utili, orchestrazione dove necessaria ed esperienza nativa iOS, valutando comunque soluzioni riusabili prima di implementarle.
- **Firesync o altri progetti** possono coprire acquisizione, sincronizzazione e automazione ove effettivamente adatti. Non assumere supporto o compatibilità senza verifica.
- Evitare database, job runner, servizi, cache, copie di file o stati paralleli se la capacità già esistente fornisce lo stesso risultato. Definire ownership e source of truth prima di aggiungere persistenza.

Questi confini sono una **direzione da verificare**, non la descrizione di un'architettura finale già realizzata.

## Processo vincolante per le decisioni future

1. Registrare la funzionalità nella [matrice di ricerca](../research/REUSE-ASSESSMENT.md), con stato CURRENT/PLANNED/EXPERIMENTAL/DEFERRED e livello di evidenza.
2. Verificare comportamento esistente, necessità dell'utente e possibili alternative.
3. Cercare capacità ufficiali e progetti esterni; confermare versioni, API, licenze e limiti su fonti aggiornate.
4. Se una dipendenza è decisiva o incerta, realizzare un test/PoC ristretto e ripetibile, senza mettere automaticamente il prototipo in produzione.
5. Proporre per ciascuna funzione un esito motivato: **REUSE / ADAPT / REPLACE / CUSTOM / DEFER / DROP**, con rischi e vincoli.
6. Richiedere la scelta del proprietario sulle alternative che modificano comportamento, UX o ambito; non trasformare ipotesi di prodotto in requisiti impliciti.
7. Solo dopo la scelta, aggiornare roadmap e documenti, poi implementare in passi verificabili. Riconsiderare la scelta se cambiano le evidenze.

## Alternative considerate

- **Riscrivere internamente tutte le capacità:** respinta come default, perché duplica lavoro e oneri senza un vantaggio dimostrato.
- **Usare esclusivamente Fireshare:** respinta come vincolo assoluto, perché esistono esigenze potenzialmente non coperte e soluzioni valide fuori dal suo ecosistema.
- **Reuse-first con estensioni selettive:** **scelta** per ridurre duplicazioni e concentrare lo sviluppo sulle differenze utili.

## Conseguenze

Vantaggi attesi: minori superfici di bug, manutenzione e codice; migliore compatibilità con upstream; più tempo sulla differenziazione di Clipper.

Costi e rischi: dipendenza da upstream, cambi API/licenze, limiti funzionali, migrazioni e possibili problemi di integrazione. Sono necessari versionamento, verifica pratica e piano di sostituzione proporzionati all'importanza del componente. Il riuso non giustifica dipendenze inutili o fork non mantenibili.

## Evidenza e limiti

- Decisione di prodotto: **confermata nella conversazione del 2026-10-28**.
- Base locale: codice CLI e iOS ispezionato a fini di orientamento; **nessun test o aggiornamento del server live** eseguito durante questa documentazione.
- Compatibilità esatta con Fireshare/Firesync e inventario completo del software esterno: **DA VERIFICARE nella fase di ricerca**, non approvati in questo ADR.

## Riferimenti

- [Piano e matrice di ricerca](../research/REUSE-ASSESSMENT.md)
- [Stato del progetto](../STATUS.md)
- [Fireshare upstream](https://github.com/fireshare-app/fireshare)
- [Firesync upstream](https://github.com/fireshare-app/firesync)

**Regola di modifica:** se questa decisione viene sostituita, aggiungere un nuovo ADR che la supersede; non cancellare la motivazione storica.
