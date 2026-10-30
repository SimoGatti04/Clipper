# Clipper — Roadmap

**Stato:** **M4 — pubblicazione dei sorgenti COMPLETATA**; C1–C4 sono fasi di ricerca e decisione, non un backlog di implementazione approvato.

La monorepo [SimoGatti04/Clipper](https://github.com/SimoGatti04/Clipper) è pubblica, sanificata e distribuita sotto MIT. La priorità ora è **verificare cosa riusare prima di sviluppare nuove capacità**. Le aree funzionali sono descritte nella [matrice reuse-first](research/REUSE-ASSESSMENT.md); i principi sono in [ADR-0001](decisions/ADR-0001-reuse-first.md), [ADR-0002](decisions/ADR-0002-public-unified-repository.md) e [ADR-0003](decisions/ADR-0003-public-release-choices.md).

1. **C0 — Baseline e sicurezza (P0):** **COMPLETATA per il rilascio source-only**: audit e sanificazione Git, credenziali, dati privati, dipendenze e asset. Le verifiche del runtime Fireshare reale rimangono nella ricerca C1.
2. **C0-R — Repository pubblica unificata:** **COMPLETATA**. CLI Python, app iOS/iPadOS, documentazione e test in un'unica monorepo; R08 QA CLI PASS, R09-B AppIcon integrata, R09-C licensing e packaging PASS, R09-QA contenuto source-only PASS, R10 root commit `581a5a941bb4a88345d2f5b6818a47b3ce767de5` e history scan PASS, R11 push pubblico di `main` e verifica remota PASS.
3. **C1 — Mappa capacità Fireshare/Firesync:** verificare endpoint, permessi, versioni, stati e casi di errore prima di duplicare funzionalità.
4. **C2 — Ricerca OSS esterna:** valutare alternative pubbliche e gratuite, compatibilità, licenze, ownership dei dati e costi di gestione.
5. **C3 — Feasibility e UX:** PoC mirati solo per decisioni ad alto rischio; distinguere fatti verificati, ipotesi e desideri di prodotto.
6. **C4 — Decisioni e backlog:** approvare singolarmente le funzionalità e registrare le decisioni in ADR.

## Gate completati e prossimi passi

- **R09-B/R09-C:** **COMPLETATI**, con AppIcon A «Clip Stack», nome visualizzato, LICENSE MIT, provenance e packaging pubblicati; i 46 PNG legacy sono rimasti esclusi.
- **R09-QA:** **PASS source-only**, con limiti ambientali espliciti nella ripetizione delle prove Xcode/Python; test completi riferiti da R09-C.
- **R10:** **COMPLETATO**, Clean Genesis con un solo root commit e scansione della storia e dei metadati Git PASS.
- **R11:** **COMPLETATO**, pubblicazione autorizzata su GitHub del solo `main`, SHA e contenuti verificati.
- **Post-R11:** aggiornamento documentale circoscritto, come commit normale successivo; senza amend o alterazioni dei sorgenti.
- **Successivo:** C1/C2 mappatura Fireshare/Firesync e alternative OSS; C3 PoC mirati con autorizzazioni necessarie; C4 decisioni di prodotto prima delle implementazioni.
