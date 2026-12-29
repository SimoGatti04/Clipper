# Clipper — Architettura

**Stato:** baseline CURRENT verificata staticamente e con test sintetici; P0 Fireshare v1.9.0 ha superato uno smoke **live sintetico** limitato a upload, indicizzazione, metadati, dedup e cleanup (vedi [STATUS](STATUS.md)). Il flusso R1/F1 è **in implementazione incrementale**: inventario locale, coordinatore local-only e verifica d’identità di volume sono coperti da test sintetici; non è una validazione live né un flusso operativo di upload.

## Obiettivo

Clipper organizza clip videoludiche e le rende consultabili tramite Fireshare. La baseline pubblica contiene due applicazioni; l’architettura target R1 approvata per stage 0 è distinta dall’implementazione incrementale F1 già avviata (vedi [ADR-0005](decisions/ADR-0005-r1-core-and-workflow.md) e [STATUS](STATUS.md)); R1 non è completo né validato live. La monorepo contiene:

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

La pubblicazione source-only M4 è conclusa. Il target [R1 pipeline-first](ROADMAP.md) ha perimetro in [ADR-0004](decisions/ADR-0004-pipeline-first-release.md) e architettura stage-0 approvata in [ADR-0005](decisions/ADR-0005-r1-core-and-workflow.md): Core Python one-shot + CLI in-process, SQLite locale; F1 acquisizione da SSD precede F2 organizzazione. Il target è in implementazione incrementale: i slice F1 locali già descritti nello STATUS sono verificati offline, ma upload operativo e validazione dell’istanza restano bloccati/non verificati. iOS è post-R1. I dossier [F1](research/F1-ACQUISITION-DEEP-DIVE.md) conservano evidenze e alternative valutate, subordinate alle decisioni ADR.
