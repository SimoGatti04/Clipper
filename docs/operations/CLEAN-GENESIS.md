# Clean Genesis e pubblicazione

**Stato:** pianificato. R09-B/R09-C hanno completato in privato AppIcon «Clip Stack», nome visualizzato, `LICENSE` MIT, provenance, notice e metadata di packaging; non creano commit, remote o pubblicazione.

## Perché clean genesis

Il progetto originale contiene un repository iOS annidato con una storia breve, modifiche non committate e metadati locali; la root Python/documentazione non è versionata. La decisione ADR-0003 preserva tutto in privato e crea una nuova storia pubblica, senza importare commit o metadati personali della lineage originale.

## Preservazione privata

Prima di qualsiasi gate futuro devono restare disponibili e verificati:

- l'originale completo con working tree e repository iOS annidato;
- lo snapshot R02 e i checkpoint delle remediation;
- il checkpoint della candidate pre-R09-A e il checkpoint pre-R09-C;
- il registro reale, la configurazione locale e i media, fuori dalla repository pubblica;
- i 46 PNG AppIcon legacy, esclusi dalla distribuzione.

I checkpoint sono artefatti privati di recovery: non vanno modificati, rinominati o usati per esperimenti Git.

## Stato candidate

La candidate privata è su `main` unborn, senza remote e senza commit. L'indice contiene esclusivamente la allowlist preparata dai task. Le modifiche non staged e i file ignorati non entrano in un export `git checkout-index`.

## Gate R10 — primo commit e history scan

R10 può iniziare solo dopo:

- `LICENSE` MIT con titolare/anno confermati — **COMPLETO in R09-C**;
- AppIcon approvata e integrata; master/provenienza R09-B e build con catalogo reale — **COMPLETO**;
- build iOS pulita verificata — **PASS da staged**;
- metadati di packaging e notice verificati — **COMPLETO in R09-C**;
- identità autore/committer pubblica approvata, preferibilmente indirizzo GitHub noreply verificato — **APERTO**;
- owner e nome del repository GitHub approvati — **APERTO**;
- autorizzazione esplicita al primo commit e alla scansione della nuova storia — **APERTO**.

Sequenza proposta:

1. Verificare che originale, snapshot e checkpoint siano invariati.
2. Esportare l'indice staged in una directory pulita e ripetere i test.
3. Eseguire `git diff --cached --check` e la scansione Infisical sui soli file staged.
4. Impostare l'identità Git solo nel repository candidato, con valori approvati; non usare configurazioni globali o email private.
5. Creare **un solo commit radice** con la candidate verificata. Non importare storia o commit del repository iOS originale.
6. Scansionare la nuova storia (`infisical scan --log-opts=--all` o equivalente verificato) e controllare autori, date e messaggi.
7. Non aggiungere remote e non pubblicare: attendere un'autorizzazione separata.

## Gate R11 — pubblicazione GitHub

La pubblicazione richiede:

- repository target creato o selezionato dal proprietario;
- visibilità pubblica approvata;
- remote configurato senza credenziali nel repository;
- controllo finale del commit e della history;
- autorizzazione esplicita al push.

Non usare force-push, riscritture o modifiche di visibilità per correggere problemi emersi dopo il push. In caso di errore, fermarsi e ripristinare/valutare in privato.

## Rollback e recovery

Prima del commit, la candidate può essere ricostruita dai checkpoint privati. Dopo un commit locale, non riscrivere la storia originale: conservare il commit, correggere con un commit successivo o ripristinare la candidate privata con un'operazione autorizzata. Qualsiasi recovery deve essere verificato con hash e clean-room.

## Limiti

- Una scansione dei file staged non copre la storia: entrambe sono necessarie.
- Un `.gitignore` non rimuove dati già presenti nella cronologia o nell'indice.
- Un export clean-room non include asset ignorati: l'assenza di un asset deve essere trattata come errore, non aggirata copiando file privati.
