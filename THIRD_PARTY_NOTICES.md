# Third-party notices

Questo documento descrive componenti esterni usati o richiesti da Clipper. Non modifica né sostituisce le licenze originali. Nessun sorgente di Fireshare, Firesync o altro progetto è stato copiato o vendorizzato nella candidate.

## Licenza del progetto

Il **codice originale Clipper** e l'**AppIcon originale A «Clip Stack»** sono distribuiti sotto licenza **MIT**, secondo il testo in [`LICENSE`](LICENSE). Copyright (c) 2026 Simone Gatti.

La licenza MIT del progetto si applica a:

- sorgenti Python e Swift originali del progetto;
- documentazione originale e file di configurazione di esempio;
- master vettoriale `apps/ios/AppIconSource/ClipStack.svg`;
- raster derivato `apps/ios/ClipperApp/Assets.xcassets/AppIcon.appiconset/ClipStack-1024.png`.

Non si applica a:

- i **46 PNG AppIcon legacy**, la cui provenienza non è stata dimostrata: restano esclusi dalla repository pubblicabile e non sono distribuiti;
- dipendenze Python o transitive, strumenti di sistema, SDK Apple, modelli, marchi e servizi esterni;
- media, configurazioni locali, registri di elaborazione o altri dati privati.

## Dipendenze Python

Le dipendenze sono richieste dal progetto ma non sono vendorizzate; conservano le rispettive licenze.

| Componente | Ruolo | Licenza osservata |
|---|---|---|
| `requests` | client HTTP | Apache-2.0 |
| `charset-normalizer` | dipendenza transitiva di `requests` | MIT |
| `idna` | dipendenza transitiva di `requests` | BSD-3-Clause |
| `urllib3` | dipendenza transitiva di `requests` | MIT |
| `certifi` | dipendenza transitiva di `requests` | MPL-2.0 |
| `Pillow` | elaborazione immagini/frame | MIT-CMU |
| `pymediainfo` | wrapper Python per MediaInfo | MIT |
| `PyYAML` | parsing configurazione YAML | MIT |
| `tqdm` | barre di avanzamento | MPL-2.0 AND MIT |
| `xxhash` | hashing veloce | BSD-2-Clause |

Le versioni minime sono in `pyproject.toml`. Le licenze sopra sono state confrontate con i metadata delle versioni risolte nell'ambiente di verifica R09-C; eventuali aggiornamenti futuri delle dipendenze devono essere ricontrollati. Tali licenze non sono sostituite dalla MIT di Clipper.

## Strumenti e servizi esterni

FFmpeg, MediaInfo, Xcode e gli SDK Apple, Fireshare, Firesync, Jellyfin, IGDB, SteamGridDB, Ollama e gli eventuali modelli usati hanno termini e licenze propri. Clipper può integrarli tramite API o comandi esterni, senza incorporarne il codice nella repository.

## Asset grafici

L'AppIcon A «Clip Stack» è un'opera originale dell'owner, coperta da MIT secondo la root `LICENSE`. I 46 PNG AppIcon legacy non sono inclusi, non sono richiesti dalla build pubblica e non sono coperti dalla licenza del progetto. Nessun asset grafico di terzi è vendorizzato.

## Packaging

`pyproject.toml` dichiara la licenza MIT e include `LICENSE` e questo notice tra i license file della distribuzione. La presenza di questo documento non implica che componenti o dati di terzi siano stati licenziati dal progetto.
