# ADR-0002 — Una sola repository pubblica per Clipper e app iOS

- **Stato decisionale:** ACCEPTED (obiettivo e vincoli confermati dal proprietario).
- **Stato esecutivo:** M4 completato e verificato (R10–R11); la successiva correzione documentale è nel commit `562108d65616d5b21db175f3d63df16b7d679ac3`. Nessuna nuova pubblicazione è autorizzata da questo ADR.
- **Data:** 2026-10-28.
- **Ambito:** CLI Python, app iOS/iPadOS, documentazione e test.
- **Collegamento:** [ADR-0001 — Reuse-first](ADR-0001-reuse-first.md).

> ADR-0003 ha successivamente approvato una nuova AppIcon originale e un clean genesis pubblico, preservando privatamente la storia iOS originale. Le fasi e gli aggiornamenti seguenti sono il registro storico della decisione; non sono istruzioni operative correnti.

## Contesto

Clipper comprende una CLI Python e un client SwiftUI. All'avvio della migrazione il codice e i documenti non condividevano una root Git; l'app aveva una propria storia Git. L'owner richiedeva un'unica repository pubblica per entrambi i client, preservando il lavoro preesistente e non esponendo configurazioni locali, credenziali, registri o dati personali.

L'obiettivo non era pubblicare automaticamente il contenuto disponibile: storia, asset, licenza, identità Git, segreti e artefatti dovevano superare verifiche e decisioni esplicite. La preservazione degli originali e dei checkpoint è avvenuta in privato; i relativi dettagli di ubicazione non fanno parte del record pubblico.

## Decisione approvata

1. Unificare CLI e app iOS/iPadOS in una monorepo pubblica, mantenendo confini di prodotto e toolchain distinti.
2. Riutilizzare la storia esistente solo se recuperabile e pubblicabile in sicurezza; altrimenti proporre e approvare una storia pubblica nuova, preservando l'originale privatamente.
3. Escludere credenziali, configurazioni personali, dati reali, cache, build output e asset senza diritti verificati.
4. Separare audit, preparazione, convalida, commit iniziale, scansione della nuova history, push e verifica pubblica. Ogni gate di pubblicazione richiede autorizzazione dell'owner.
5. Non ritirare o cancellare la struttura originaria prima di provare preservazione e assenza di dipendenze.

## Fasi originariamente previste

- **M0 — Audit read-only:** inventario Git, sorgenti, dati, segreti e dipendenze; rischi e fattibilità.
- **M1 — Proposta:** layout, riuso della history, trattamento della configurazione, licenza e test di accettazione.
- **M2 — Preparazione isolata:** organizzazione dei sorgenti e documenti, ignore/configurazione d'esempio, senza modifiche ai servizi live.
- **M3 — Convalida:** scansioni dei contenuti destinati alla pubblicazione, CLI, packaging, documenti e build/test Xcode quando disponibili.
- **M4 — Pubblicazione controllata:** solo con approvazioni esplicite; verificare repository, branch e contenuto remoto.
- **M5 — Ritiro della vecchia struttura:** solo dopo una verifica separata di preservazione e dipendenze. Nessun ritiro è implicato da M4.

## Alternative considerate

- **Due repository separate per CLI e app:** respinta, perché l'owner ha richiesto una sola repository.
- **Nuova history pubblica:** non era il default; è stata scelta in ADR-0003 per ridurre l'esposizione della storia precedente, conservandola privatamente.
- **Riuso diretto della history iOS:** inizialmente preferito da verificare, ma subordinato all'audit e alla pubblicabilità dei contenuti.
- **Pubblicare senza gate o cancellare l'originale:** respinto.

## Registro storico di esecuzione

- **R01–R04 (28–29 ottobre 2026):** discovery e remediation del candidato; l'audit ha distinto sorgente pubblicabile da stato locale. R04 risultò parziale: riferimenti ad asset non disponibili e gate di licenza/history ancora aperti. La scansione dei soli file non fu trattata come scansione della history.
- **R05–R07 (29 ottobre 2026):** QA indipendente trovò regressioni e rischi nel percorso CLI di mutazione; test sintetici riprodussero problemi di consistenza/rollback. Furono richieste correzioni mirate e failure-injection test; questi resoconti storici non equivalgono a una verifica del codice corrente.
- **R06B–R08:** rapporti successivi descrissero miglioramenti fail-closed e transactional e un QA CLI mirato PASS. I rapporti esecutivi non vanno confusi con una nuova approvazione di feature o con verifiche live.
- **R09-A/R09-B:** preparazione privata; AppIcon originale A «Clip Stack» e display name integrati. Le build iOS riportate in questa fase riguardavano il candidato allora verificato.
- **R09-C/R09-QA:** licenza MIT e ambito degli asset decisi in ADR-0003; QA di contenuti/licenza/segreti completato sul candidato. Stato e conteggio dello staging erano evidenze di quella fase, non autorizzazioni permanenti.
- **R10 (30 ottobre 2026):** clean genesis locale verificata: root commit `581a5a941bb4a88345d2f5b6818a47b3ce767de5`, tree `d9941da15f37624ebc7af5b53a061d7005987bf8`. Il rapporto R10 dichiara history scan senza finding. Vedi [CLEAN-GENESIS](../operations/CLEAN-GENESIS.md).
- **R11 (30 ottobre 2026):** repository pubblica, branch `main`, root commit e tree verificati direttamente; M4 source publication chiuso. Vedi [stato licenza](../operations/LICENSE-STATUS.md) e [STATUS](../STATUS.md).
- **Post-R11:** aggiornamento solo documentale nel commit `562108d65616d5b21db175f3d63df16b7d679ac3`, parent `581a5a941bb4a88345d2f5b6818a47b3ce767de5`; il rapporto disponibile dichiara che non furono modificati codice, test, asset o licenza. L'allineamento locale successivo è lavoro separato e non autorizza commit/push.

## Conseguenze e limiti

La monorepo pubblica facilita la manutenzione congiunta dei client; repository pubblica e clean genesis non certificano ogni feature, servizio esterno o percorso di migrazione. Verifiche storiche sono attribuite ai rispettivi rapporti e non sono ripetute automaticamente. Lo stato corrente e i limiti di verifica sono in [STATUS](../STATUS.md) e [ARCHITECTURE](../ARCHITECTURE.md); la selezione di funzionalità resta subordinata ad ADR-0001 e alla matrice [reuse assessment](../research/REUSE-ASSESSMENT.md).
