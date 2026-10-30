# Clipper — Roadmap

**Stato:** pianificazione; non è un backlog di implementazione approvato.

La priorità è preparare una repository pubblica unica, verificabile e sicura, riusando ciò che esiste prima di aggiungere nuove capacità. Le aree funzionali sono descritte nella [matrice reuse-first](research/REUSE-ASSESSMENT.md); i principi sono in [ADR-0001](decisions/ADR-0001-reuse-first.md), [ADR-0002](decisions/ADR-0002-public-unified-repository.md) e [ADR-0003](decisions/ADR-0003-public-release-choices.md).

1. **C0 — Baseline e sicurezza (P0):** completare l'audit Git, configurazione, credenziali, dati privati, servizi e dipendenze. **Eseguito in area privata; nessun dato sensibile entra nella repository.**
2. **C0-R — Repository pubblica unificata:** consolidare CLI Python, app iOS/iPadOS, documentazione e test in una sola monorepo. R08 ha chiuso il gate CLI; R09-B ha integrato la grafica A «Clip Stack», impostato il nome visualizzato e verificato la build pulita; R09-C ha finalizzato LICENSE, provenance, notice e metadata di packaging. R10 preparerà il primo commit sanificato solo dopo identità e autorizzazioni dedicate.
3. **C1 — Mappa capacità Fireshare/Firesync:** verificare endpoint, permessi, versioni, stati e casi di errore prima di duplicare funzionalità.
4. **C2 — Ricerca OSS esterna:** valutare alternative pubbliche e gratuite, compatibilità, licenze, ownership dei dati e costi di gestione.
5. **C3 — Feasibility e UX:** PoC mirati solo per decisioni ad alto rischio; distinguere fatti verificati, ipotesi e desideri di prodotto.
6. **C4 — Decisioni e backlog:** approvare singolarmente le funzionalità e registrare le decisioni in ADR.

## Gate immediati

- **R09-B/R09-C:** **COMPLETE nella candidate privata**; asset A «Clip Stack», nome visualizzato, LICENSE MIT, provenance e packaging verificati. Nessun PNG legacy o grafica non verificata entra nello staging.
- **QA release indipendente:** deve riesaminare il contenuto finale staged, inclusa la licenza e il packaging.
- **R10:** primo commit locale solo dopo approvazione dell'identità pubblica, del repository target e autorizzazione esplicita; poi scansione della nuova storia.
- **R11:** pubblicazione GitHub solo dopo autorizzazione separata, controllo finale del commit e nessuna esposizione di dati privati.
