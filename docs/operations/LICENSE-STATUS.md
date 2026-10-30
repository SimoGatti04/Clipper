# Stato della licenza

## Applicazione

La licenza **MIT** è applicata al codice originale Clipper e all'AppIcon originale A «Clip Stack», inclusi il master SVG e il raster PNG derivato. Il testo è in [`LICENSE`](../../LICENSE), con intestazione:

`Copyright (c) 2026 Simone Gatti`

La decisione è registrata in [ADR-0003](../decisions/ADR-0003-public-release-choices.md). La verifica dei sorgenti e della storia iOS disponibile non ha rilevato contributori o copyright di terzi da attribuire separatamente.

## Ambito e esclusioni

La MIT non copre:

- i 46 PNG AppIcon legacy, esclusi dalla repository e non distribuiti;
- dipendenze Python e transitive;
- FFmpeg, MediaInfo, Xcode/SDK Apple, Fireshare, Firesync, Jellyfin, IGDB, SteamGridDB, Ollama, modelli, marchi o servizi esterni;
- configurazioni locali, registri, media o dati privati.

## Metadata di packaging

`pyproject.toml` dichiara `license = "MIT"` e include `LICENSE` e `THIRD_PARTY_NOTICES.md` tra i file di licenza. README, provenance e notices descrivono lo stesso ambito.

## Prima della pubblicazione

Restano da chiudere solo i gate Git e di rilascio, non la licenza:

1. approvare identità autore/committer e indirizzo pubblico;
2. definire repository target e remote;
3. autorizzare separatamente il primo commit e la scansione della nuova storia;
4. autorizzare separatamente il push e la pubblicazione.
