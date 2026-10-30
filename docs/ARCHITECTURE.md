# Clipper — Architettura

**Stato:** CURRENT verificato staticamente e tramite test sintetici; nessuna verifica live dei servizi.

## Obiettivo

Clipper organizza clip videoludiche e le rende consultabili tramite Fireshare. Il progetto è una monorepo con due eseguibili indipendenti:

- CLI Python per ingestione, classificazione, metadati, deduplicazione e upload;
- app iOS/iPadOS SwiftUI per autenticazione, consultazione, filtri, assegnazione dei giochi e player.

## Layout

```text
cli/
  clipper.py
  config.example.yaml
  modules/
  tests/
apps/ios/
  ClipperApp.xcodeproj/
  ClipperApp/
  ClipperAppTests/
  ClipperAppUITests/
docs/
  decisions/
  design/
  operations/
  research/
pyproject.toml
THIRD_PARTY_NOTICES.md
```

## CLI Python

Flusso principale:

```text
inbox → metadati/fallback vision → rilevamento gioco → deduplicazione
      → preparazione/remux → upload Fireshare → registro locale
```

Confini:

- `cli/modules/metadata_extractor.py`: metadati e parsing filename;
- `frame_extractor.py` e `game_detector.py`: frame, FFmpeg, IGDB/Ollama;
- `dedup.py` e `game_fixer.py`: registro locale, deduplicazione e correzioni transazionali;
- `fireshare_client.py` e `jellyfin_client.py`: integrazioni HTTP;
- `clipper.py`: orchestrazione e interfaccia argparse.

Il registro `processed.json` e la configurazione reale sono dati locali, non sorgenti pubblicabili. Gli override `--config` e `--processed-log` devono essere propagati a lettura, scrittura, deduplicazione e `--fix`.

## App iOS/iPadOS

L'app usa SwiftUI, URLSession/AVFoundation e Keychain. L'URL del server e le credenziali sono configurati dall'utente e memorizzati localmente nel Keychain. Il progetto Xcode non contiene team, profili o certificati.

La build e la firma dipendono dall'ambiente Apple dell'utente. I test di release devono usare un clone pulito, `CODE_SIGNING_ALLOWED=NO` per la compilazione non firmata e nessuna credenziale reale.

## Dati e sicurezza

Non sono versionati:

- `config.yaml` e varianti locali;
- `processed.json` e registri reali;
- media, frame, librerie, cache e output di build;
- credenziali, token, certificati e chiavi;
- DerivedData, `xcuserdata` e configurazioni personali Xcode;
- asset AppIcon legacy non approvati.

## Integrazioni esterne

Fireshare, Firesync, IGDB/Twitch, SteamGridDB, Jellyfin e Ollama restano sistemi esterni. La repository non ne copia il codice e non modifica il loro deployment. Le verifiche di contratto e i test live sono gate separati.

## Direzione pianificata

La priorità è pubblicare una candidate riproducibile e sicura, non aggiungere funzionalità. Le decisioni di prodotto restano nella matrice R-01…R-18 e richiedono valutazione esplicita del proprietario.
