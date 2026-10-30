# Clean Genesis e pubblicazione

**Stato:** **COMPLETATO (R10–R11, 2026-10-30)**. Il Clean Genesis e la pubblicazione source-only sono stati verificati; le sezioni R10/R11 documentano le attività **già eseguite**, non un nuovo invito a committare o pubblicare.

## Perché clean genesis

La baseline storica aveva un repository iOS annidato con modifiche locali, mentre la root Python/documentazione non era versionata. ADR-0003 ha preservato tutto privatamente e avviato una **nuova storia pubblica**, senza importare i commit del repository iOS originale né i relativi artefatti privati.

## Preservazione privata

Restano da preservare e non devono essere modificati durante i lavori successivi:

- l'originale completo con working tree e repository iOS annidato;
- lo snapshot R02 e i checkpoint delle remediation;
- il checkpoint della candidate pre-R09-A e il checkpoint pre-R09-C;
- il registro reale, la configurazione locale e i media, fuori dalla repository pubblica;
- i 46 PNG AppIcon legacy, esclusi dalla distribuzione.

I checkpoint sono artefatti privati di recovery: non vanno modificati, rinominati o usati per esperimenti Git.

## Stato della storia pubblica

La candidate era inizialmente `main` unborn con 69 file staged. **R10** ha creato un solo root commit locale `581a5a941bb4a88345d2f5b6818a47b3ce767de5` e collegato `origin` a `git@github.com:SimoGatti04/Clipper.git`; **R11** ha pubblicato il solo branch `main` con un push normale non forzato. Le modifiche successive sono commit ordinari: non modificare o riscrivere la genesis. La working tree locale va mantenuta allineata a `origin/main`.

## R10 — primo commit locale e history scan (COMPLETATO)

I gate richiesti all'epoca, ora chiusi, erano:

- `LICENSE` MIT con titolare/anno confermati — **COMPLETO in R09-C**;
- AppIcon approvata e integrata; master/provenienza R09-B e build con catalogo reale — **COMPLETO**;
- build iOS pulita verificata — **PASS da staged**;
- metadati di packaging e notice verificati — **COMPLETO in R09-C**;
- identità autore/committer approvata — **COMPLETO**. L'owner ha autorizzato l'uso della configurazione Git globale esistente con la propria email personale (pubblica nei metadati), senza override locale;
- repository GitHub `SimoGatti04/Clipper` e remote SSH approvati — **COMPLETO**;
- autorizzazione esplicita al primo commit e alla scansione della nuova storia — **COMPLETO / ESEGUITO**.

Sequenza storica applicata (non rieseguire):

1. Verificare che originale, snapshot e checkpoint siano invariati.
2. Usare l'export staged da 69 file già verificato da R09-C/R09-QA; senza modificare contenuto o asset.
3. Verificare il diff staged; R09-C/R09-QA hanno scansionato i file staged, R10 ha effettuato anche lo scan della storia e dei metadati del nuovo commit.
4. Usare la configurazione Git globale esistente con nome e email personale **esplicitamente approvati dal proprietario** per author e committer; nessuna configurazione utente locale dedicata.
5. Creare un solo root commit dai 69 file verificati, SHA `581a5a941bb4a88345d2f5b6818a47b3ce767de5`, senza importare storia iOS originale — **COMPLETO**.
6. Scansionare storia e metadata Git tramite Infisical, con zero finding — **COMPLETO R10**.
7. Collegare `origin` con URL SSH approvato in R10; attendere autorizzazione separata prima del push R11 — **ENTRAMBI I GATE COMPLETATI**.

## R11 — pubblicazione GitHub (COMPLETATA)

La pubblicazione è avvenuta con autorizzazione esplicita e i seguenti controlli:

- repository target `SimoGatti04/Clipper` creata dal proprietario e verificata pubblica;
- visibilità pubblica approvata;
- `origin` configurato con URL SSH, senza password/token nel repository;
- commit root e history scan PASS, 69 file pubblicabili, assenza di PNG legacy;
- autorizzazione separata al push R11, seguita da un unico `git push -u origin main` normale e verifica della ref remota sullo SHA del root commit — **COMPLETO**.

Non usare force-push, riscritture o modifiche di visibilità per correggere problemi emersi dopo il push. In caso di errore, fermarsi e ripristinare/valutare in privato.

## Rollback e recovery

I checkpoint privati consentono il recupero della baseline storica. Non riscrivere il root commit pubblico: per correzioni usare commit successivi e revisionati, con push non forzati. Qualsiasi recovery deve essere verificato con hash e autorizzazioni appropriate.

## Limiti

- Una scansione dei file staged non copre la storia: entrambe sono necessarie.
- Un `.gitignore` non rimuove dati già presenti nella cronologia o nell'indice.
- Un export clean-room non include asset ignorati: l'assenza di un asset deve essere trattata come errore, non aggirata copiando file privati.
