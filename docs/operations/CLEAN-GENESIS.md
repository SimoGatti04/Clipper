# Clean Genesis e pubblicazione

**Stato:** **COMPLETATO (R10–R11, 30 ottobre 2026).** Questo è un record storico di gate eseguiti, non un runbook per creare commit o pubblicare di nuovo.

## Decisione e preservazione

ADR-0003 ha approvato una nuova history pubblica source-only per evitare di trasferire automaticamente la storia iOS preesistente. La storia originale, gli snapshot e i dati non pubblicabili sono stati mantenuti privatamente; questo documento non registra le loro ubicazioni né istruzioni per modificarli. Gli asset legacy senza approvazione sono rimasti esclusi.

## R10 — clean genesis e verifica della history

Il rapporto R10 registra un unico root commit locale `581a5a941bb4a88345d2f5b6818a47b3ce767de5`, tree `d9941da15f37624ebc7af5b53a061d7005987bf8` e 69 file. L'owner approvò esplicitamente l'identità Git globale esistente per author/committer, sapendo che l'email sarebbe stata visibile nei metadati pubblici; non fu impostato un override locale. L'autorizzazione coprì commit iniziale e history scan del nuovo contenuto; il rapporto dichiara zero finding nella scansione di history e metadati Git. Questi sono risultati storici riferiti, non una scansione di questo worktree.

## R11 — verifica della pubblicazione

Con autorizzazione separata fu pubblicato il branch `main` del repository GitHub `SimoGatti04/Clipper`. Il rapporto R11 dichiara verificati direttamente visibilità pubblica, ref remoto, commit root, tree, `LICENSE` MIT e AppIcon approvata. La pubblicazione source-only chiuse M4; non autorizzò il ritiro della struttura originale né modifiche successive non approvate.

## Correzione documentale post-pubblicazione

Un commit documentale ordinario, `562108d65616d5b21db175f3d63df16b7d679ac3`, ha aggiornato il record dopo R11; il parent dichiarato è il root R10 `581a5a941bb4a88345d2f5b6818a47b3ce767de5`. Il rapporto post-pubblicazione dichiara invariati codice, test, asset e licenza e 69 blob complessivi. Questa cronologia resta evidenza di pubblicazione passata, non un permesso di push futuro.

## Riferimenti

- [ADR-0002 — repository pubblica unica](../decisions/ADR-0002-public-unified-repository.md)
- [ADR-0003 — licenza, AppIcon e clean genesis](../decisions/ADR-0003-public-release-choices.md)
- [Stato della licenza](LICENSE-STATUS.md)
- [Stato e limiti di verifica](../STATUS.md)
