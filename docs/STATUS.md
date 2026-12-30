# Clipper — Stato

**Ultimo aggiornamento:** 2026-12-30. **Branch unico:** `main` (locale e remoto `origin/main`, worktree unico).

## Baseline pubblicata e verifica locale

- **Pubblicazione source-only (M4):** completata sotto licenza MIT (`main` su [SimoGatti04/Clipper](https://github.com/SimoGatti04/Clipper)).
- **P0 Fireshare 1.9.0:** integrato su `main` (`c3dae38`), smoke live sintetico limitato documentato in [FIRESHARE-LIVE-SMOKE.md](operations/FIRESHARE-LIVE-SMOKE.md).
- **Test offline CLI (`make check`):** **364/364 PASS** (suite sintetica completa eseguita da `cli/` con `unittest`), `py_compile` e `git diff --check` PASS. Fix incluso: `test_session_cli_requires_all_gates_and_explicit_execute_limits` reso deterministico anche sotto PTY patchando `sys.stdin`.

## Stato F1 (acquisizione locale e ricognizione Fireshare)

Evidenze **owner-reported** sul database reale SQLite v7 (`inventory.sqlite3`, backup v6 conservato in Application Support; non letto dagli agenti):

- **Inventario locale SHA-256 completo:** 2 sorgenti HISTORIC, **847/847 occorrenze verificate**, **802 contenuti distinti**, **34 gruppi duplicati**, **45 copie extra** (0 cross-sorgente).
- **Prima ricognizione Fireshare chiusa (`r1 reconcile-progress`):** **392/392 gruppi video locali eleggibili osservati**, **305 `remote_exists_candidate`** (xxh3 dei primi 16 MiB), **87 `reported_absent_at_check_time`**, **0 indeterminati**.
- **Ripartizione formati (G0 PASS):** 341 MP4 (305 candidate, 36 assenti), 51 MOV (0 candidate, 51 assenti), `mixed=0`.
- **Capability istanza (G1 PASS):** estensioni video dichiarate `m4v,mov,mp4,webm` (MOV e MP4 supportati).

## Gate F1 ancora aperti

| Gate | Stato | Dettaglio |
| --- | --- | --- |
| **G0 — Audit offline** | **PASS** | 392/392 video, 305/87/0, ripartizione MOV/MP4 confermata. |
| **G1 — Capability server** | **PASS** | `m4v,mov,mp4,webm` confermati GET token-only. |
| **G2-A — Correlazione metadati** | **PASS** | Catalogo 358 record (+1 dal pilot G5; completezza non verificata); su 87 assenti: **43 `possible_metadata_match`, 7 `ambiguous`, 37 `no_metadata_candidate`**. |
| **G2-B — Confronto metadati locali** | **PASS (49/49)** | Indici `0–3` (4/4) e batch `4–48` (45/45 `succeeded`, `--use-keychain`, 2026-12-30). Nel batch 4–48: **38 `metadata_consistent`, 1 `metadata_unknown`, 6 `metadata_not_compared`**, 0 conflitti; totale **42/49 `metadata_consistent`**. |
| **G3 — Prontezza upload negativi** | **NOT RUN** | Rivalidazione locale e fresh lookup immediato prima di eventuali POST. |
| **G4 — Privacy tecnica** | **PASS (default)** | `r1 privacy-check` live owner-reported (2026-12-30): `app_config.video_defaults.private=true`. Readback privacy sul singolo media resta parte del pilot G5. |
| **G5 — Import controllato** | **PILOT PASS (1/38)** | Primo upload reale `r1 upload-pilot` (`candidate_index=0`, 2026-12-30): G4 fresco `true`, HTTP `201` (`accepted_not_indexed`), readback successivo **`available=true`, `private=true`, `state=private_verified_candidate`, `observation_saved=true`**. Rebase `st_dev` eseguito con Volume UUID invariato (`41/41` e `806/806 unchanged`). |

I dettagli completi dei gate sono in [F1-POST-RECONCILIATION-GATES.md](operations/F1-POST-RECONCILIATION-GATES.md).

## Componenti R1/F1 implementati in `cli/core/`

- Inventario SQLite v7, backup/migrazione sicura `migrate-v7`, identità volume macOS (`diskutil` + Volume UUID) e guard `/Volumes`.
- Deduplica SHA-256, selezione canonica deterministica, staging evidenze legacy (`processed.json`).
- Adapter Fireshare GET-only, probe singolo e batch/sessione riprendibili con journal append-only.
- Correlatore metadati G2-A/G2-B e bridge locale `ffprobe` no-follow/fd.
- Uploader con intent durevole e blocco `privacy_unverified` (nessun upload live eseguito).

## Prossimi passi consigliati

1. **Chiudere F1:** completare G4 (readback booleano privacy) e decidere se proseguire con G2-B sui restanti 45 gruppi / autorizzare un primo pilot G5.
2. **Avviare F2:** organizzazione automatica, riconoscimento gioco, titolo/data e flusso di revisione manuale.
3. **Post-R1:** app iOS/iPadOS SwiftUI.

## Limiti correnti

- I test offline (`make check`) non attestano il comportamento live di Fireshare, IGDB, Ollama o SSD fisici.
- Gli esiti `remote_exists_candidate` usano xxh3 sui primi 16 MiB e non equivalgono a SHA-256 remoto integrale.
- Nessun upload, delete o modifica remota è autorizzato senza conferma esplicita del proprietario.
