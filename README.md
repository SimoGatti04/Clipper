# Clipper

Clipper organizza clip videoludiche: una CLI Python le indicizza, deduce gioco e metadati e le carica su un server Fireshare; un'app iOS/iPadOS SwiftUI (post-R1) consente di consultare la libreria risultante.

> **Stato:** monorepo pubblica su [GitHub — SimoGatti04/Clipper](https://github.com/SimoGatti04/Clipper), unico branch `main`. Licenza **MIT** per codice originale e AppIcon A «Clip Stack»; nome visualizzato **Clip Stack**, nome tecnico `Clipper`. Pubblicazione source-only; non è una distribuzione App Store.

## Struttura

```text
.
├── cli/                  # CLI Python, cli/core/ (R1/F1), moduli legacy e test sintetici
├── apps/ios/             # progetto Xcode e sorgenti SwiftUI (post-R1)
├── docs/                 # architettura, ADR, roadmap, stato e procedure operative
├── Makefile              # runner unico per check e test offline
├── pyproject.toml        # packaging e console script `clipper`
├── uv.lock               # dipendenze bloccate
├── LICENSE               # MIT
└── THIRD_PARTY_NOTICES.md
```

## Requisiti

- macOS o Linux con **Python 3.12+** e **[uv](https://docs.astral.sh/uv/)**
- **FFmpeg** / `ffprobe` e **MediaInfo/libmediainfo**
- opzionale: **Ollama** con un modello vision per fallback locale
- per l'app iOS: **Xcode** su macOS

```bash
brew install ffmpeg libmediainfo
# opzionale
brew install ollama && ollama pull gemma3:12b
```

## Installazione e verifica rapida

```bash
uv sync --locked
uv run clipper --help
make check    # py_compile + suite test offline (364 test) + git diff --check
make test     # sola suite test offline
```

## Configurazione locale

Non versionare mai configurazioni reali, credenziali, registri, database o media.

```bash
cp cli/config.example.yaml cli/config.yaml
# compilare cli/config.yaml in locale senza committarlo
```

## Uso CLI (pipeline storica)

```bash
clipper --help
clipper --dry-run
clipper --list-processed
clipper --from 2025-06-01 --to 2025-06-30
clipper --game "Nome Gioco"
clipper --reprocess
clipper --fix "Nome errato" "Nome corretto"
clipper --config cli/config.yaml --processed-log ./processed.json --dry-run
```

## Uso CLI `r1` (acquisizione locale F1 e riconciliazione Fireshare)

Stato dettagliato e gate attuali in [docs/STATUS.md](docs/STATUS.md) e [docs/operations/F1-POST-RECONCILIATION-GATES.md](docs/operations/F1-POST-RECONCILIATION-GATES.md).

Comandi principali:

```bash
# Inventario locale SQLite (policy: baseline | historic)
clipper r1 config --root /percorso/sorgente --volume-id ID-STABILE --policy historic
clipper r1 status --database /percorso/inventory.sqlite3
clipper r1 duplicates --database /percorso/inventory.sqlite3
clipper r1 plan --database /percorso/inventory.sqlite3
clipper r1 plan --deduplicated-summary --database /percorso/inventory.sqlite3
clipper r1 run --local-only --volume-id ID-STABILE --database /percorso/inventory.sqlite3

# Migrazione schema SQLite v6 -> v7 (preflight read-only di default)
clipper r1 migrate-v7 --database /percorso/inventory.sqlite3
clipper r1 migrate-v7 --database /percorso/inventory.sqlite3 --backup-dir /percorso/backup --apply

# Riconciliazione read-only su journal SQLite v7 e Fireshare
clipper r1 reconcile-status --database /percorso/inventory.sqlite3
clipper r1 reconcile-progress --database /percorso/inventory.sqlite3 --endpoint https://example.invalid
clipper r1 reconcile-audit --database /percorso/inventory.sqlite3 --endpoint https://example.invalid
clipper r1 reconcile-correlate --database /percorso/inventory.sqlite3 --endpoint https://example.invalid
clipper r1 reconcile-batch --database /percorso/inventory.sqlite3 --endpoint https://example.invalid
clipper r1 reconcile-session --database /percorso/inventory.sqlite3 --endpoint https://example.invalid

# Sonde singole esplicite (read-only)
clipper r1 privacy-check --endpoint https://example.invalid --live-read-only --execute
clipper r1 remote-probe --help
clipper r1 remote-unique-probe --help
```

Tutti i comandi di riconciliazione lavorano in sola lettura SQLite / dry-run per impostazione predefinita; la modalità live richiede flag espliciti (`--live-read-only --execute`), TTY e credenziali/token inseriti con prompt nascosto.

## Documentazione

- [docs/STATUS.md](docs/STATUS.md) — stato verificato, numeri attuali e blocchi aperti
- [docs/ROADMAP.md](docs/ROADMAP.md) — percorso F1 → F2 → R1 (iOS post-R1)
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — componenti e confini
- [docs/decisions/README.md](docs/decisions/README.md) — indice ADR (`ADR-0001`…`ADR-0005`)
- [docs/operations/F1-POST-RECONCILIATION-GATES.md](docs/operations/F1-POST-RECONCILIATION-GATES.md) — gate G0–G5 F1
