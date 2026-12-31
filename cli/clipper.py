#!/usr/bin/env python3
"""
Clipper — Game Clip Organizer
Processa clip video da Inbox → Jellyfin Library (TV Show) con metadati generati.

Utilizzo:
    python clipper.py                          # processa tutto l'inbox (ricorsivo)
    python clipper.py clip1.mov clip2.mov      # file specifici per nome
    python clipper.py --file clip.mov          # file specifico (alternativa)
    python clipper.py --dry-run
    python clipper.py --verbose
    python clipper.py --list-processed

Ignorare percorsi: crea .clipperignore nella root dell'inbox (formato gitignore).
"""

import argparse
import fnmatch
import getpass
import json
import logging
import re
import shutil
import subprocess
import sys
import time
import warnings
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path

import yaml
from tqdm import tqdm

if __package__:
    from .modules.metadata_extractor import extract_metadata
    from .modules.frame_extractor import extract_frames, extract_thumbnail, check_ffmpeg, cleanup_frames, remux_to_mp4
    from .modules.game_detector import detect_game, validate_game_igdb, download_game_poster, unload_vision_model
    from .modules.nfo_generator import generate_episode_nfo, generate_season_nfo
    from .modules.file_manager import copy_clip_to_library, get_next_episode_number, cleanup_temp_frames
    from .modules.dedup import DedupChecker, ProcessedLogError, _load_log, _log_path, list_processed
    from .modules.game_fixer import (
        fix_game_name, expand_pattern, parse_spec_file,
        FixOperationError, Transaction, _group_by_episode, _next_episode_number,
        _replace_episode_number,
    )
    from .modules.jellyfin_client import refresh_library, refresh_series, refresh_series_episodes, cleanup_empty_seasons, trigger_and_wait_scan
    from .modules.fireshare_client import from_config as fireshare_from_config
    from .core.coordinator import run_local_only
    from .core.inventory import (
        ImportPolicy, read_local_deduplicated_plan_summary, read_local_duplicate_summary,
        read_local_plan, read_source_status, scan_source,
    )
    from .core.volume_identity import resolve_volume_identity
    from .core.fireshare_probe import (
        FireshareProbeError, probe_known_remote_video, probe_one_verified_video,
        probe_one_unique_verified_video, validate_probe_arguments, validate_remote_watch_link,
    )
    from .core.fireshare_observations import (
        ExistenceObservationError, read_existence_observation_summary,
        read_reconcile_audit, read_reconcile_progress, record_existence_observation,
        validate_existence_observation_target,
    )
    from .core.fireshare_correlation import (
        CorrelationError, FireshareAdminCatalogClient,
        correlate_absent_metadata, enrich_correlated_metadata,
        read_absent_correlation_snapshot, summarize_remote_metadata_quality,
        validate_catalog_timeout,
    )
    from .core.fireshare_local_metadata import (
        LocalMetadataReadError, read_verified_local_video_metadata,
        review_allowlist_for_correlation,
    )
    from .core.inventory_backup import MigrationWorkflowError, run_v7_migration_workflow
    from .core.fireshare_batch import (
        DEFAULT_BATCH_INTERVAL_SECONDS, DEFAULT_SESSION_INTERVAL_SECONDS,
        DEFAULT_SESSION_ITEMS, DEFAULT_SESSION_RUNTIME_SECONDS,
        ReconcileBatchError, read_reconcile_batch_preflight,
        read_reconcile_session_preflight, reconcile_batch_lock,
        run_reconcile_batch, run_reconcile_session,
        validate_reconcile_batch_options, validate_reconcile_session_options,
    )
    from .core.fireshare_remote import FireshareMediaKind, FireshareRemoteAdapter
    from .core.fireshare_upload import (
        PrivateDefaultProof, UploadState, upload_pending_occurrence,
    )
    from .core.fireshare_reconcile import (
        FireshareDetailsReader, reconcile_upload_operation,
    )
    from .core.f2_organize import (
        group_unknown_by_folder, load_classifications,
        plan_organization_from_database, save_classifications,
        summarize_organize_plan,
    )
    import requests
else:
    from modules.metadata_extractor import extract_metadata
    from modules.frame_extractor import extract_frames, extract_thumbnail, check_ffmpeg, cleanup_frames, remux_to_mp4
    from modules.game_detector import detect_game, validate_game_igdb, download_game_poster, unload_vision_model
    from modules.nfo_generator import generate_episode_nfo, generate_season_nfo
    from modules.file_manager import copy_clip_to_library, get_next_episode_number, cleanup_temp_frames
    from modules.dedup import DedupChecker, ProcessedLogError, _load_log, _log_path, list_processed
    from modules.game_fixer import (
        fix_game_name, expand_pattern, parse_spec_file,
        FixOperationError, Transaction, _group_by_episode, _next_episode_number,
        _replace_episode_number,
    )
    from modules.jellyfin_client import refresh_library, refresh_series, refresh_series_episodes, cleanup_empty_seasons, trigger_and_wait_scan
    from modules.fireshare_client import from_config as fireshare_from_config
    from core.coordinator import run_local_only
    from core.inventory import (
        ImportPolicy, read_local_deduplicated_plan_summary, read_local_duplicate_summary,
        read_local_plan, read_source_status, scan_source,
    )
    from core.volume_identity import resolve_volume_identity
    from core.fireshare_probe import (
        FireshareProbeError, probe_known_remote_video, probe_one_verified_video,
        probe_one_unique_verified_video, validate_probe_arguments, validate_remote_watch_link,
    )
    from core.fireshare_observations import (
        ExistenceObservationError, read_existence_observation_summary,
        read_reconcile_audit, read_reconcile_progress, record_existence_observation,
        validate_existence_observation_target,
    )
    from core.fireshare_correlation import (
        CorrelationError, FireshareAdminCatalogClient,
        correlate_absent_metadata, enrich_correlated_metadata,
        read_absent_correlation_snapshot, summarize_remote_metadata_quality,
        validate_catalog_timeout,
    )
    from core.fireshare_local_metadata import (
        LocalMetadataReadError, read_verified_local_video_metadata,
        review_allowlist_for_correlation,
    )
    from core.inventory_backup import MigrationWorkflowError, run_v7_migration_workflow
    from core.fireshare_batch import (
        DEFAULT_BATCH_INTERVAL_SECONDS, DEFAULT_SESSION_INTERVAL_SECONDS,
        DEFAULT_SESSION_ITEMS, DEFAULT_SESSION_RUNTIME_SECONDS,
        ReconcileBatchError, read_reconcile_batch_preflight,
        read_reconcile_session_preflight, reconcile_batch_lock,
        run_reconcile_batch, run_reconcile_session,
        validate_reconcile_batch_options, validate_reconcile_session_options,
    )
    from core.fireshare_remote import FireshareMediaKind, FireshareRemoteAdapter
    from core.fireshare_upload import (
        PrivateDefaultProof, UploadState, upload_pending_occurrence,
    )
    from core.fireshare_reconcile import (
        FireshareDetailsReader, reconcile_upload_operation,
    )
    from core.f2_organize import (
        group_unknown_by_folder, load_classifications,
        plan_organization_from_database, save_classifications,
        summarize_organize_plan,
    )
    import requests


def setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("PIL").setLevel(logging.WARNING)


def _find_default_config() -> Path:
    """Risolve il percorso predefinito della configurazione.
    Cerca in ordine:
    1. config.yaml nella directory corrente (cwd)
    2. config.yaml nella root del monorepo (parent della cartella cli)
    3. config.yaml nella cartella cli/
    4. Fallback: cli/config.yaml
    """
    cwd_cfg = Path.cwd() / "config.yaml"
    if cwd_cfg.is_file():
        return cwd_cfg
    cli_dir = Path(__file__).resolve().parent
    root_cfg = cli_dir.parent / "config.yaml"
    if root_cfg.is_file():
        return root_cfg
    in_cli = cli_dir / "config.yaml"
    if in_cli.is_file():
        return in_cli
    return in_cli


def load_config(config_path: Path) -> dict:
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_ignore_patterns(inbox_path: Path) -> list[str]:
    """Legge .clipperignore dalla root dell'inbox (formato gitignore)."""
    ignore_file = inbox_path / ".clipperignore"
    if not ignore_file.exists():
        return []
    lines = ignore_file.read_text(encoding="utf-8").splitlines()
    patterns = [l.strip() for l in lines if l.strip() and not l.startswith("#")]
    if patterns:
        logging.getLogger("clipper").info(
            ".clipperignore: %d pattern caricati", len(patterns)
        )
    return patterns


def _is_ignored(file_path: Path, inbox_root: Path, patterns: list[str]) -> bool:
    """Controlla se un file corrisponde a uno dei pattern di ignore."""
    relative = file_path.relative_to(inbox_root)
    rel_str = str(relative)
    for pattern in patterns:
        # Pattern cartella (es. "SomeFolder/") — ignora tutto dentro
        if pattern.endswith("/"):
            dir_name = pattern.rstrip("/")
            if any(part == dir_name for part in relative.parts):
                return True
        else:
            # Match su nome file o path relativo
            if fnmatch.fnmatch(relative.name, pattern) or fnmatch.fnmatch(rel_str, pattern):
                return True
    return False


def _parse_date_arg(value: str) -> datetime:
    """Accetta YYYY-MM-DD o YYYYMMDD e ritorna un datetime."""
    value = value.strip().replace("-", "")
    try:
        return datetime.strptime(value, "%Y%m%d")
    except ValueError:
        raise argparse.ArgumentTypeError(f"Data non valida: '{value}' (usa YYYY-MM-DD o YYYYMMDD)")


def _clip_date(path: Path) -> datetime:
    """Estrae la data dal filename (YYYYMMDD_...) oppure usa la mtime del file."""
    m = re.match(r"^(\d{8})", path.stem)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y%m%d")
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime)


def _apply_date_filter(files: list[Path], date_from: datetime | None, date_to: datetime | None, log) -> list[Path]:
    if not date_from and not date_to:
        return files
    filtered = [f for f in files if
                (date_from is None or _clip_date(f) >= date_from) and
                (date_to is None or _clip_date(f) <= date_to)]
    if len(filtered) != len(files):
        log.info("Filtro data: %d → %d file", len(files), len(filtered))
    return filtered


def scan_inbox(inbox_path: Path, supported_extensions: list[str]) -> list[Path]:
    """Scansiona ricorsivamente l'inbox ignorando i pattern in .clipperignore."""
    ignore_patterns = load_ignore_patterns(inbox_path)
    files: list[Path] = []
    for ext in supported_extensions:
        files.extend(inbox_path.rglob(f"*{ext}"))
        files.extend(inbox_path.rglob(f"*{ext.upper()}"))
    files = sorted(set(files))
    if ignore_patterns:
        before = len(files)
        files = [f for f in files if not _is_ignored(f, inbox_path, ignore_patterns)]
        ignored = before - len(files)
        if ignored:
            logging.getLogger("clipper").info("  %d file ignorati da .clipperignore", ignored)
    return files


def check_prerequisites(config: dict) -> list[str]:
    errors = []
    if not Path(config["paths"]["inbox"]).exists():
        errors.append(f"Inbox non trovata: {config['paths']['inbox']}")
    library = config["paths"].get("library", "")
    if library and "<" not in library and not Path(library).exists():
        errors.append(f"Libreria non trovata: {library}")
    if not check_ffmpeg():
        errors.append("ffmpeg non trovato. Installa con: brew install ffmpeg")
    try:
        import pymediainfo  # noqa: F401
    except ImportError:
        errors.append("pymediainfo non installato. Esegui: pip install pymediainfo")
    return errors


def process_clip(
    video_path: Path,
    config: dict,
    dedup: DedupChecker,
    fireshare=None,
    dry_run: bool = False,
    vision_keep_loaded: bool = True,
    force_game: str | None = None,
    force_reprocess: bool = False,
) -> dict:
    log = logging.getLogger("clipper")
    temp_dir = Path(config["paths"]["temp_frames"])
    unknown_folder = config["processing"]["unknown_game_folder"]

    if not dry_run and not force_reprocess:
        is_dup, reason = dedup.is_duplicate(video_path)
        if is_dup:
            log.info("SKIP %s (%s)", video_path.name, reason)
            return {"status": "skipped", "reason": reason}

    if not dry_run and fireshare is None:
        log.error("  Fireshare non configurato — impossibile procedere all'upload per %s", video_path.name)
        return {"status": "error", "error": "Fireshare non configurato"}

    log.info("▶ Processo: %s", video_path.name)
    temp_dir.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = None

    try:
        # FASE 1: Metadati nativi
        log.info("  [1/3] Estrazione metadati...")
        validator = (lambda name: bool(validate_game_igdb(name, config))) if config.get("igdb") else None
        native_meta = extract_metadata(video_path, config, game_validator=validator)
        game_name = force_game or native_meta.get("game") or unknown_folder
        if force_game:
            log.info("  Gioco: %s (forzato) | Data: %s", game_name, native_meta.get("date", "?"))
        else:
            log.info("  Gioco: %s | Data: %s", game_name, native_meta.get("date", "?"))

        # FASE 2: Vision fallback se gioco sconosciuto
        if game_name == unknown_folder and config["models"].get("vision"):
            log.info("  [2/3] Gioco non rilevato — analisi frame con vision...")
            try:
                frames = extract_frames(
                    video_path, temp_dir,
                    frame_interval_seconds=config["processing"]["frame_interval_seconds"],
                    resize=config["processing"].get("frame_resize", 672),
                )
                if frames:
                    detected = detect_game(frames, config, keep_loaded=vision_keep_loaded)
                    if detected:
                        game_name = detected
                        native_meta["game"] = game_name
                        log.info("  Gioco rilevato da vision: %s", game_name)
            except Exception as e:
                log.warning("  Vision fallita: %s", e)
            finally:
                cleanup_frames(temp_dir)
        else:
            log.info("  [2/3] Gioco già noto")

        title = native_meta.get("title")  # None se non trovato nei metadati

        # Fallback data → data modifica file (= data download/copia)
        date = native_meta.get("date")
        if date is None:
            date = datetime.fromtimestamp(video_path.stat().st_mtime)
            log.info("  Data: non trovata nei metadati, uso data file: %s",
                     date.strftime("%Y-%m-%d"))
        if isinstance(date, str):
            try:
                date = datetime.fromisoformat(date)
                date_str = date.strftime("%Y-%m-%d")
            except Exception:
                date_str = date[:10]
        elif hasattr(date, "strftime"):
            date_str = date.strftime("%Y-%m-%d")
        else:
            date_str = str(date)[:10]

        log.info("  Titolo: %s | Data: %s", title or "(nessuno)", date_str)

        # Nome file: YYYY-MM-DD_NomeGioco_Titolo.mp4 oppure YYYY-MM-DD_NomeGioco.mp4
        safe_game = re.sub(r'[<>:"/\\|?*]', "", game_name).strip()
        if title:
            safe_title = re.sub(r'[<>:"/\\|?*]', "", title).strip()
            upload_name = f"{date_str}_{safe_game}_{safe_title}.mp4"
        else:
            upload_name = f"{date_str}_{safe_game}.mp4"

        if dry_run:
            log.info("  [DRY RUN] → %s", upload_name)
            return {"status": "dry_run", "title": title}

        # FASE 3: Converti MOV → MP4 se necessario, poi upload
        log.info("  [3/3] Upload su Fireshare...")

        if fireshare is None:
            log.error("  Fireshare non configurato — impossibile procedere all'upload per %s", video_path.name)
            return {"status": "error", "error": "Fireshare non configurato"}

        upload_path = video_path
        tmp_mp4: Path | None = None

        if video_path.suffix.lower() == ".mov":
            tmp_mp4 = temp_dir / upload_name
            log.info("  Remux MOV → MP4...")
            remux_to_mp4(video_path, tmp_mp4)
            upload_path = tmp_mp4

        upload_outcome = fireshare.upload(
            upload_path, upload_name,
            title=title,
            recorded_at=date,
            game_name=game_name if game_name != unknown_folder else None,
        )

        # Gestione esiti tipizzati (UploadOutcome) o tupla compatibile
        is_ok = getattr(upload_outcome, "ok", None)
        if is_ok is None and isinstance(upload_outcome, (tuple, list)):
            is_ok = bool(upload_outcome[0])
            video_id = upload_outcome[1] if len(upload_outcome) > 1 else None
            outcome_status = "ok" if is_ok else "error"
            outcome_error = None if is_ok else "Upload Fireshare fallito"
        else:
            is_ok = upload_outcome.ok
            video_id = upload_outcome.video_id
            outcome_status = upload_outcome.status
            outcome_error = upload_outcome.error

        if not is_ok:
            if outcome_status == "partial":
                log.warning("  ⚠ Stato parziale Fireshare per %s: %s (video_id: %s)", upload_name, outcome_error, video_id)
                return {
                    "status": "partial",
                    "title": title,
                    "video_id": video_id,
                    "destination": f"fireshare/{upload_name}",
                    "error": outcome_error or "Upload accettato ma non completamente finalizzato su Fireshare",
                }
            return {"status": "error", "error": outcome_error or "Upload Fireshare fallito"}

        try:
            dedup.mark_processed(
                video_path,
                Path("fireshare") / upload_name,
                size=video_path.stat().st_size,
                fireshare_video_id=video_id,
            )
        except Exception as e:
            log.error("  ⚠ Upload Fireshare riuscito (video_id: %s) ma registrazione locale fallita: %s", video_id, e)
            log.warning("  ATTENZIONE: clip caricata su Fireshare ma non registrata in processed.json. Necessaria riconciliazione remota prima di riprovare.")
            return {
                "status": "partial",
                "title": title,
                "video_id": video_id,
                "destination": f"fireshare/{upload_name}",
                "error": f"Upload Fireshare riuscito ma registrazione locale fallita: {e}",
            }

        log.info("  ✓ %s", upload_name)
        return {"status": "ok", "title": title, "video_id": video_id, "destination": f"fireshare/{upload_name}"}

    except Exception as e:
        log.error("  ✗ Errore: %s", e, exc_info=True)
        return {"status": "error", "error": str(e)}

    finally:
        try:
            cleanup_temp_frames(temp_dir)
        finally:
            if tmp_mp4 is not None:
                try:
                    tmp_mp4.unlink(missing_ok=True)
                except OSError as e:
                    log.warning("Impossibile rimuovere temporaneo remux %s: %s", tmp_mp4.name, e)


def sync_library(library_path: Path, config: dict) -> int:
    """
    Sincronizza la libreria Jellyfin:
    - Propaga poster.jpg dalla cartella gioco a tutte le stagioni (aggiorna se più recente)
    - Mergia stagioni anomale (non 'Season 01') in Season 01 con renumbering
    - Sposta clip nella root del gioco (mostrate come 'Stagione sconosciuta') in Season 01
    """
    log = logging.getLogger("clipper")
    supported_ext = set(config["processing"]["supported_extensions"])

    game_folders = sorted(f for f in library_path.iterdir() if f.is_dir() and not f.name.startswith("."))
    poster_synced = 0
    seasons_merged = 0
    clips_moved = 0

    for game_folder in game_folders:
        game_name = game_folder.name
        poster = game_folder / "poster.jpg"
        season_01 = game_folder / "Season 01"

        # 1. Sync poster.jpg a tutte le stagioni
        if poster.exists():
            for season_dir in sorted(game_folder.glob("Season *")):
                season_poster = season_dir / "poster.jpg"
                if not season_poster.exists() or poster.stat().st_mtime > season_poster.stat().st_mtime:
                    shutil.copy2(poster, season_poster)
                    poster_synced += 1
                    log.info("Poster → %s/%s", game_name, season_dir.name)

        # 2. Mergia stagioni anomale in Season 01
        other_seasons = sorted(d for d in game_folder.glob("Season *") if d.name != "Season 01")
        for other_season in other_seasons:
            files = [f for f in other_season.iterdir() if f.is_file()]
            if not files:
                other_season.rmdir()
                continue
            log.info("Stagione anomala: %s/%s (%d file)", game_name, other_season.name, len(files))
            try:
                answer = input(f"  Mergare '{other_season.name}' → 'Season 01' per {game_name}? [S/n]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                answer = "n"
            if answer not in ("", "s", "si", "y", "yes"):
                continue

            season_01.mkdir(parents=True, exist_ok=True)
            txn = Transaction()
            next_ep = _next_episode_number(season_01)
            for ep_num, ep_files in sorted(_group_by_episode(other_season).items()):
                new_ep = next_ep
                next_ep += 1
                for f in ep_files:
                    new_name = _replace_episode_number(f.name, new_ep)
                    log.info("    %s → Season 01/%s", f.name, new_name)
                    txn.move_file(f, season_01 / new_name)
            txn.schedule_delete(other_season)
            txn.commit()
            seasons_merged += 1

        # 3. Sposta clip nella root del gioco → Season 01
        root_clips = [f for f in game_folder.iterdir()
                      if f.is_file() and f.suffix.lower() in supported_ext]
        for clip in root_clips:
            log.info("Clip nella root: %s/%s", game_name, clip.name)
            try:
                answer = input(f"  Spostare '{clip.name}' in Season 01? [S/n]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                answer = "n"
            if answer not in ("", "s", "si", "y", "yes"):
                continue
            season_01.mkdir(parents=True, exist_ok=True)
            dest = season_01 / clip.name
            shutil.move(str(clip), dest)
            # Sposta anche NFO e thumbnail associati
            for companion in [clip.with_suffix(".nfo"), clip.with_name(clip.stem + "-thumb.jpg")]:
                if companion.exists():
                    shutil.move(str(companion), season_01 / companion.name)
            log.info("  Spostato in Season 01")
            clips_moved += 1

    # 4. Crea season.nfo mancanti in ogni cartella Season *
    season_nfos_created = 0
    for game_folder in game_folders:
        for season_dir in sorted(game_folder.glob("Season *")):
            season_nfo = season_dir / "season.nfo"
            if not season_nfo.exists():
                # Estrae numero stagione dal nome cartella (es. "Season 01" → 1)
                m = re.search(r"Season\s+(\d+)", season_dir.name, re.IGNORECASE)
                season_num = int(m.group(1)) if m else 1
                season_nfo.write_text(generate_season_nfo(season_num), encoding="utf-8")
                log.info("season.nfo creato: %s/%s", game_folder.name, season_dir.name)
                season_nfos_created += 1
    if season_nfos_created:
        log.info("season.nfo creati: %d (prevengono 'Stagione sconosciuta')", season_nfos_created)

    # 5. Rinomina file con prefisso gioco sbagliato + correggi NFO
    files_renamed = _fix_file_prefixes(library_path, log)
    if files_renamed:
        log.info("File rinominati: %d (prefisso gioco non corrispondeva alla cartella)", files_renamed)

    nfo_fixed = _fix_nfo_consistency(library_path, log)
    if nfo_fixed:
        log.info("NFO corretti: %d (showtitle, episode number o title errati)", nfo_fixed)

    log.info("Sync completato: %d poster aggiornati, %d stagioni mergiate, %d clip spostate",
             poster_synced, seasons_merged, clips_moved)

    # Avvia scansione e aspetta completamento, poi elimina stagioni vuote
    log.info("Avvio scansione Jellyfin e attendo completamento...")
    completed = trigger_and_wait_scan(config, timeout=300)
    if not completed:
        refresh_library(config)
        log.info("Attendo 30s per completamento scan...")
        time.sleep(30)

    removed = cleanup_empty_seasons(config)
    if removed:
        log.info("Jellyfin: %d stagioni vuote rimosse", removed)
    return 0


def _fix_file_prefixes(library_path: Path, log) -> int:
    """
    Rinomina i file in ogni Season * quando:
    1. Il PREFISSO (prima di SxxEyy) non corrisponde al nome cartella gioco
       Es: "EA Sports FC 24 S01E05 Gran Gol.mov" → "Fifa S01E05 Gran Gol.mov"
    2. Il TITOLO (dopo SxxEyy) è il nome di un altro gioco in libreria o una variante DLC
       Es: "Fifa S01E07 FIFA 15.mp4" → "Fifa S01E07 Fifa.mp4"
       Es: "Fall Guys S01E01 Fall Guys Free Range Fall Guys Pack.mp4" → "Fall Guys S01E01 Fall Guys.mp4"
    Ritorna il numero di file rinominati.
    """
    renamed = 0
    ep_re = re.compile(r"^(.*?)\s*(S\d+E\d+)\s+(.*?)$", re.IGNORECASE)

    # Raccoglie tutti i nomi gioco noti (per rilevare titoli sbagliati cross-gioco)
    known_games = {f.name for f in library_path.iterdir() if f.is_dir() and not f.name.startswith(".")}

    for game_folder in sorted(f for f in library_path.iterdir() if f.is_dir() and not f.name.startswith(".")):
        game_name = game_folder.name
        for season_dir in game_folder.glob("Season *"):
            for f in sorted(season_dir.iterdir()):
                if not f.is_file():
                    continue
                m = ep_re.match(f.stem)
                if not m:
                    continue
                prefix, epnum, title = m.group(1).strip(), m.group(2), m.group(3).strip()

                new_prefix = prefix
                new_title = title

                # 1. Correggi prefisso sbagliato
                if prefix != game_name:
                    new_prefix = game_name

                # 2. Correggi titolo: vecchio gioco da altra libreria
                if title in known_games and title != game_name:
                    new_title = game_name

                # 3. Correggi titolo: DLC/variant — titolo inizia col nome gioco + testo extra
                elif (title.lower().startswith(game_name.lower() + " ")
                      and len(title) > len(game_name) + 3):
                    new_title = game_name

                # 4. Correggi titolo: variante che contiene game_name come parola chiave
                elif (game_name.lower() in title.lower()
                      and title.lower() != game_name.lower()
                      and title not in known_games):
                    new_title = game_name

                if new_prefix == prefix and new_title == title:
                    continue  # nessuna modifica necessaria

                new_name = f"{new_prefix} {epnum} {new_title}{f.suffix}"
                new_path = season_dir / new_name
                if new_path.exists() and new_path != f:
                    log.debug("  Skip (esiste già): %s", new_name)
                    continue
                log.info("  Rinomino: %s → %s", f.name, new_name)
                f.rename(new_path)
                renamed += 1

    return renamed


def _fix_nfo_consistency(library_path: Path, log) -> int:
    """
    Scansiona tutti gli NFO episodio nella libreria e corregge:
    - <showtitle> che non corrisponde al nome cartella gioco
    - <episode> che non corrisponde al numero nell'SxxEyy del filename
    - <title> che è il nome di un altro gioco in libreria (rimasto da prima di un --fix)
    Ritorna il numero di NFO modificati.
    """
    fixed = 0
    ep_re = re.compile(r"S\d+E(\d+)", re.IGNORECASE)

    # Raccoglie tutti i nomi gioco noti (per rilevare titoli sbagliati cross-gioco)
    known_games = {f.name for f in library_path.iterdir() if f.is_dir() and not f.name.startswith(".")}

    for game_folder in sorted(f for f in library_path.iterdir() if f.is_dir() and not f.name.startswith(".")):
        game_name = game_folder.name
        for nfo in game_folder.glob("Season */*.nfo"):
            try:
                content = nfo.read_text(encoding="utf-8")
                updated = content

                # Correggi showtitle
                updated = re.sub(
                    r"<showtitle>[^<]*</showtitle>",
                    f"<showtitle>{game_name}</showtitle>",
                    updated,
                )

                # Correggi numero episodio dal filename (se il file ha SxxEyy)
                m = ep_re.search(nfo.stem)
                if m:
                    ep_from_filename = int(m.group(1))
                    updated = re.sub(
                        r"<episode>\d+</episode>",
                        f"<episode>{ep_from_filename}</episode>",
                        updated,
                    )

                # Correggi <title> se è rimasto sbagliato da prima del --fix:
                # 1. Titolo = nome di un altro gioco in libreria
                # 2. Titolo = "<game_name>: DLC Name" o "DLC Part game_name" (IGDB o vecchio nome)
                # 3. Titolo contiene il game_name come parola chiave (varianti come "Olympic Games Tokyo 2020...")
                title_m = re.search(r"<title>([^<]*)</title>", updated)
                if title_m:
                    current_title = title_m.group(1).strip()
                    is_wrong_game = current_title in known_games and current_title != game_name
                    is_dlc_suffix = (current_title.startswith(f"{game_name}:") or
                                     current_title.startswith(f"{game_name} -") or
                                     (current_title.lower().startswith(game_name.lower() + " ")
                                      and len(current_title) > len(game_name) + 3))
                    # Varianti: title contiene game_name come parte centrale (es. "Olympic Games Tokyo 2020...")
                    is_variant = (game_name.lower() in current_title.lower()
                                  and current_title.lower() != game_name.lower()
                                  and current_title not in known_games)
                    if is_wrong_game or is_dlc_suffix or is_variant:
                        updated = re.sub(
                            r"<title>[^<]*</title>",
                            f"<title>{game_name}</title>",
                            updated,
                        )
                        log.debug("  Titolo corretto: '%s' → '%s' in %s", current_title, game_name, nfo.name)

                if updated != content:
                    nfo.write_text(updated, encoding="utf-8")
                    fixed += 1

            except Exception as e:
                log.debug("Errore NFO %s: %s", nfo.name, e)

    return fixed


def _positive_limit(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a positive integer") from error
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


_G2B_BATCH_MAX_ITEMS = 50
_G2B_BATCH_DEFAULT_ITEMS = 3
_G2B_BATCH_MAX_RUNTIME_SECONDS = 600.0
_KEYCHAIN_SERVICE = "clipper.fireshare"


def _read_keychain_secret(account: str) -> str | None:
    if sys.platform != "darwin":
        return None
    try:
        completed = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", _KEYCHAIN_SERVICE, "-a", account, "-w"],
            check=True, capture_output=True, text=True, timeout=5,
        )
    except Exception:
        return None
    value = completed.stdout.strip()
    return value or None


class _LocalProbeBatchFailure(Exception):
    def __init__(self, code: str, attempted: int, succeeded: int, failed_index: int | None) -> None:
        self.code = code
        self.attempted = attempted
        self.succeeded = succeeded
        self.failed_index = failed_index
        super().__init__(code)


def _resolve_g2b_local_probe_request(args):
    """Validate local-probe flags before DB, network, credentials or media.

    Returns ``(mode, start_index, item_count, error_code)``. ``mode`` is
    ``one``, ``batch`` or ``None`` when no local probe was requested.
    """
    one_requested = args.probe_local_one_index is not None
    batch_requested = args.probe_local_start_index is not None
    max_items = args.probe_local_max_items
    if one_requested and batch_requested:
        return None, 0, 0, "local_probe_modes_conflict"
    if one_requested and max_items is not None:
        return None, 0, 0, "local_probe_one_index_max_items_conflict"
    if max_items is not None and not batch_requested:
        return None, 0, 0, "local_probe_max_items_requires_start_index"
    if not one_requested and not batch_requested:
        if args.allow_local_media_read:
            return None, 0, 0, "local_probe_flags_incomplete"
        return None, 0, 0, None
    if not args.allow_local_media_read:
        return None, 0, 0, "local_probe_flags_incomplete"
    if not (args.live_read_only and args.execute):
        return None, 0, 0, "local_probe_requires_live_read_only_execute"
    if one_requested:
        if args.probe_local_one_index < 0:
            return None, 0, 0, "invalid_probe_local_one_index"
        return "one", args.probe_local_one_index, 1, None
    if args.probe_local_start_index < 0:
        return None, 0, 0, "invalid_probe_local_start_index"
    item_count = _G2B_BATCH_DEFAULT_ITEMS if max_items is None else max_items
    if type(item_count) is not int or not 1 <= item_count <= _G2B_BATCH_MAX_ITEMS:
        return None, 0, 0, "invalid_probe_local_max_items"
    return "batch", args.probe_local_start_index, item_count, None


def _g2b_local_probe_candidates(report):
    """Return the G2-A review allowlist and deterministic one-per-SHA items."""
    allowlist = review_allowlist_for_correlation(report)
    eligible_by_sha = {}
    for item in report.items:
        if item.outcome in {"possible_metadata_match", "ambiguous"}:
            eligible_by_sha.setdefault(item.local.content_sha256, item)
    eligible = sorted(eligible_by_sha.values(), key=lambda item: item.local.content_sha256)
    return allowlist, eligible


def _g2b_read_local_metadata(
    selected, *, database_path: Path, allowlist, timeout_seconds: float,
):
    if not selected.local.volume_id:
        raise LocalMetadataReadError("local_probe_volume_identity_missing")
    return read_verified_local_video_metadata(
        volume_id=selected.local.volume_id,
        relative_path=selected.local.relative_path,
        database_path=database_path,
        identity_resolver=resolve_volume_identity,
        content_sha256=selected.local.content_sha256,
        allowed_content_sha256=allowlist,
        timeout_seconds=timeout_seconds,
    )


def _run_g2b_local_probe_batch(
    *, report, remote, eligible, allowlist, start_index: int, item_count: int,
    database_path: Path, timeout_seconds: float, deadline: float,
):
    """Read one reviewed item at a time, stopping on the first failure/timeout."""
    metadata = []
    selected_items = []
    attempted = 0
    for offset in range(item_count):
        index = start_index + offset
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _LocalProbeBatchFailure(
                "local_probe_runtime_exceeded", attempted, len(metadata), index,
            )
        selected = eligible[index]
        attempted += 1
        try:
            metadata.append(_g2b_read_local_metadata(
                selected,
                database_path=database_path,
                allowlist=allowlist,
                timeout_seconds=min(timeout_seconds, remaining),
            ))
        except (LocalMetadataReadError, CorrelationError) as error:
            raise _LocalProbeBatchFailure(
                error.code, attempted, len(metadata), index,
            ) from None
        except Exception:
            raise _LocalProbeBatchFailure(
                "local_probe_failed", attempted, len(metadata), index,
            ) from None
        selected_items.append(selected)
    if time.monotonic() > deadline:
        raise _LocalProbeBatchFailure(
            "local_probe_runtime_exceeded", attempted, len(metadata), None,
        )
    try:
        enrichment = enrich_correlated_metadata(report, remote, metadata)
    except CorrelationError as error:
        raise _LocalProbeBatchFailure(
            error.code, attempted, len(metadata), None,
        ) from None
    except Exception:
        raise _LocalProbeBatchFailure(
            "local_probe_comparison_failed", attempted, len(metadata), None,
        ) from None
    return enrichment, selected_items, attempted, len(metadata)


def _r1_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="clipper r1",
        description="Comandi R1 locali; remote-probe e’ un controllo GET-only esplicito, non carica media.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    configure = commands.add_parser("config", help="registra/aggiorna una sorgente e ne scansiona l'inventario")
    configure.add_argument("--root", type=Path, required=True, help="root attualmente montata della sorgente")
    configure.add_argument("--volume-id", required=True, help="ID stabile del volume, fornito esplicitamente")
    configure.add_argument("--policy", choices=[policy.value for policy in ImportPolicy], required=True,
                           help="baseline (non importare l'esistente) oppure historic (marcalo pending import)")
    configure.add_argument("--database", type=Path, default=None, help="database SQLite (default: Application Support)")
    status = commands.add_parser("status", help="mostra stato SQLite senza accedere alle sorgenti")
    status.add_argument("--volume-id", default=None, help="limita a una sorgente")
    status.add_argument("--database", type=Path, default=None, help="database SQLite (default: Application Support)")
    duplicates = commands.add_parser("duplicates", help="conteggi deduplica locale esatta; solo SQLite read-only")
    duplicates.add_argument("--database", type=Path, default=None,
                            help="database SQLite esistente (default: Application Support)")
    reconcile_status = commands.add_parser(
        "reconcile-status", help="conteggi osservazioni esistenza Fireshare; solo SQLite read-only",
    )
    reconcile_status.add_argument("--database", type=Path, default=None,
                                  help="database SQLite v6/v7 esistente (default: Application Support)")
    reconcile_progress = commands.add_parser(
        "reconcile-progress", help="progress locale per gruppi video, senza rete o accesso ai media",
    )
    reconcile_progress.add_argument("--database", type=Path, required=True,
                                    help="database SQLite v7 esistente")
    reconcile_progress.add_argument("--endpoint", required=True,
                                    help="origine HTTPS Fireshare usata per filtrare il journal")
    reconcile_audit = commands.add_parser(
        "reconcile-audit",
        help="audit aggregato per estensione locale video; solo SQLite v7 read-only",
    )
    reconcile_audit.add_argument("--database", type=Path, required=True,
                                 help="database SQLite v7 esistente")
    reconcile_audit.add_argument("--endpoint", required=True,
                                 help="origine HTTPS Fireshare usata per filtrare il journal")
    privacy_check = commands.add_parser(
        "privacy-check",
        help="G4: verifica read-only di app_config.video_defaults.private via GET /api/admin/config",
    )
    privacy_check.add_argument("--endpoint", required=True,
                               help="origine HTTPS Fireshare, senza path")
    privacy_check.add_argument("--timeout-seconds", type=float, default=10.0,
                               help="timeout HTTP, massimo 10 secondi")
    privacy_check.add_argument("--live-read-only", action="store_true", required=True,
                               help="abilita POST /api/login (solo sessione), GET /api/loggedin "
                                    "e GET /api/admin/config; nessuna modifica")
    privacy_check.add_argument("--execute", action="store_true", required=True,
                               help="esegue il controllo live; richiede --live-read-only")
    privacy_check.add_argument("--use-keychain", action="store_true",
                               help="legge credenziali admin da macOS Keychain (service: clipper.fireshare)")
    upload_pilot = commands.add_parser(
        "upload-pilot",
        help="G5: upload controllato di 1 clip no_metadata_candidate; dry-run senza --execute",
    )
    upload_pilot.add_argument("--database", type=Path, required=True,
                              help="database SQLite v7 esistente")
    upload_pilot.add_argument("--endpoint", required=True,
                              help="origine HTTPS Fireshare, senza path")
    upload_pilot.add_argument("--candidate-index", type=int, default=0,
                              help="indice 0-based nella lista ordinata no_metadata_candidate (default: 0)")
    upload_pilot.add_argument("--timeout-seconds", type=float, default=20.0,
                              help="timeout per richiesta/chunk, massimo 60 secondi (default: 20)")
    upload_pilot.add_argument("--live-upload", action="store_true",
                              help="abilita esplicitamente upload token-branch di 1 clip")
    upload_pilot.add_argument("--execute", action="store_true",
                              help="esegue il pilot; richiede --live-upload")
    upload_pilot.add_argument("--use-keychain", action="store_true",
                              help="legge credenziali e token da macOS Keychain (service: clipper.fireshare)")
    upload_batch = commands.add_parser(
        "upload-batch",
        help="G5: upload sequenziale controllato dei no_metadata_candidate; dry-run senza --execute",
    )
    upload_batch.add_argument("--database", type=Path, required=True,
                              help="database SQLite v7 esistente")
    upload_batch.add_argument("--endpoint", required=True,
                              help="origine HTTPS Fireshare, senza path")
    upload_batch.add_argument("--max-items", type=int, default=5,
                              help="massimo video da caricare in questa passata (1–50, default: 5)")
    upload_batch.add_argument("--interval-seconds", type=float, default=2.0,
                              help="pausa minima tra upload consecutivi in secondi (default: 2)")
    upload_batch.add_argument("--timeout-seconds", type=float, default=30.0,
                              help="timeout per richiesta/chunk, massimo 60 secondi (default: 30)")
    upload_batch.add_argument("--live-upload", action="store_true",
                              help="abilita esplicitamente upload token-branch sequenziale")
    upload_batch.add_argument("--execute", action="store_true",
                              help="esegue il batch; richiede --live-upload")
    upload_batch.add_argument("--use-keychain", action="store_true",
                              help="legge credenziali e token da macOS Keychain (service: clipper.fireshare)")
    organize_plan = commands.add_parser(
        "organize-plan",
        help="F2: piano locale read-only di gioco/data/titolo dai filename; nessuna rete o modifica",
    )
    organize_plan.add_argument("--database", type=Path, required=True,
                               help="database SQLite v7 esistente")
    organize_plan.add_argument("--json", action="store_true", dest="as_json",
                               help="stampa il piano completo in formato JSON")
    organize_review = commands.add_parser(
        "organize-review",
        help="F2: raggruppa le clip unknown per cartella e permette conferma batch; read-only senza --apply",
    )
    organize_review.add_argument("--database", type=Path, required=True,
                                 help="database SQLite v7 esistente")
    organize_review.add_argument("--depth", type=int, default=2,
                                 help="profondità cartella di raggruppamento (default: 2)")
    organize_review.add_argument("--apply", action="store_true",
                                 help="chiede interattivamente il gioco per ogni gruppo e salva in f2_classifications")
    reconcile_correlate = commands.add_parser(
        "reconcile-correlate",
        help="correlazione metadata G2-A per i gruppi assenti; dry-run SQLite-only",
    )
    reconcile_correlate.add_argument("--database", type=Path, required=True,
                                     help="database SQLite v7 esistente")
    reconcile_correlate.add_argument("--endpoint", required=True,
                                     help="origine HTTPS Fireshare, senza path")
    reconcile_correlate.add_argument("--timeout-seconds", type=float, default=10.0,
                                      help="timeout HTTP, massimo 10 secondi")
    reconcile_correlate.add_argument("--live-read-only", action="store_true",
                                      help="abilita POST /api/login solo per autenticazione, "
                                           "GET /api/loggedin e una GET /api/videos; nessun upload")
    reconcile_correlate.add_argument("--execute", action="store_true",
                                      help="esegue la correlazione live; richiede --live-read-only")
    reconcile_correlate.add_argument(
        "--probe-local-one-index", type=int, default=None, metavar="N",
        help="dopo il ranking G2-A legge i metadati di una sola occorrenza locale "
             "possible/ambiguous all'indice N (0-based); richiede entrambi i gate live",
    )
    reconcile_correlate.add_argument(
        "--probe-local-start-index", type=int, default=None, metavar="N",
        help="batch locale bounded: indice iniziale 0-based nell'allowlist ordinata; "
             "richiede --allow-local-media-read --live-read-only --execute",
    )
    reconcile_correlate.add_argument(
        "--probe-local-max-items", type=int, default=None, metavar="K",
        help="batch locale: massimo 50 item consecutivi, default 3 se "
             "--probe-local-start-index e' presente",
    )
    reconcile_correlate.add_argument(
        "--use-keychain", action="store_true",
        help="legge credenziali admin da macOS Keychain (service: clipper.fireshare)",
    )
    reconcile_correlate.add_argument(
        "--allow-local-media-read", action="store_true",
        help="consenso esplicito alla lettura locale; valido solo con una modalita' "
             "probe, --live-read-only e --execute",
    )
    reconcile_batch = commands.add_parser(
        "reconcile-batch",
        help="batch sequenziale opzionale GET-only con journal v7; dry-run senza --execute",
    )
    reconcile_batch.add_argument("--database", type=Path, required=True,
                                 help="database SQLite v7 esistente")
    reconcile_batch.add_argument("--endpoint", required=True,
                                 help="origine HTTPS Fireshare, senza path")
    reconcile_batch.add_argument("--max-items", type=int, choices=(1, 2, 3), default=1,
                                 help="massimo gruppi distinti in questa invocazione (1–3)")
    reconcile_batch.add_argument(
        "--min-interval-seconds", type=float, default=DEFAULT_BATCH_INTERVAL_SECONDS,
        help="intervallo minimo tra inizi dei gruppi; non inferiore a 30 secondi",
    )
    reconcile_batch.add_argument("--timeout-seconds", type=float, default=10.0,
                                 help="timeout per richiesta, massimo 10 secondi")
    reconcile_batch.add_argument("--live-read-only", action="store_true",
                                 help="abilita esplicitamente solo GET Fireshare")
    reconcile_batch.add_argument("--record-observations", action="store_true",
                                 help="scrive nel journal SQLite v7, un risultato per gruppo")
    reconcile_batch.add_argument("--execute", action="store_true",
                                 help="esegue il batch; richiede anche --live-read-only e --record-observations")
    reconcile_session = commands.add_parser(
        "reconcile-session",
        help="sessione manuale GET-only limitata e riprendibile dal journal; dry-run predefinito",
    )
    reconcile_session.add_argument("--database", type=Path, required=True,
                                   help="database SQLite v7 esistente")
    reconcile_session.add_argument("--endpoint", required=True,
                                   help="origine HTTPS Fireshare, senza path")
    reconcile_session.add_argument("--max-items", type=int, default=DEFAULT_SESSION_ITEMS,
                                    help="limite gruppi 1–100 (default: 10)")
    reconcile_session.add_argument("--max-runtime-seconds", type=float,
                                    default=DEFAULT_SESSION_RUNTIME_SECONDS,
                                    help="budget monotono 1–1800s (default: 900)")
    reconcile_session.add_argument("--min-interval-seconds", type=float,
                                    default=DEFAULT_SESSION_INTERVAL_SECONDS,
                                    help="intervallo tra inizi, minimo 5s (default: 10)")
    reconcile_session.add_argument("--timeout-seconds", type=float, default=10.0,
                                   help="timeout per richiesta, massimo 10 secondi")
    reconcile_session.add_argument("--live-read-only", action="store_true",
                                   help="abilita esplicitamente solo GET Fireshare")
    reconcile_session.add_argument("--record-observations", action="store_true",
                                   help="scrive gli esiti nel journal SQLite v7")
    reconcile_session.add_argument("--execute", action="store_true",
                                   help="esegue la sessione; richiede i tre gate espliciti")
    migrate_v7 = commands.add_parser(
        "migrate-v7", help="migrazione esplicita v6→v7 con backup SQLite verificato; dry-run predefinito",
    )
    migrate_v7.add_argument("--database", type=Path, required=True, help="database SQLite v6 esistente")
    migrate_v7.add_argument("--backup-dir", type=Path, default=None,
                            help="directory backup (default: backups accanto al database)")
    migrate_v7.add_argument("--apply", action="store_true", help="crea e verifica backup, poi migra")
    remote_probe = commands.add_parser("remote-probe", help="un solo candidato video; Fireshare GET-only esplicito")
    remote_probe.add_argument("--live-read-only", action="store_true", required=True,
                              help="abilita esplicitamente solo GET Fireshare (nessun upload/modifica)")
    remote_probe.add_argument("--volume-id", required=True, help="sorgente già registrata")
    remote_probe.add_argument("--database", type=Path, required=True, help="database R1 esistente")
    remote_probe.add_argument("--endpoint", required=True, help="origine HTTPS Fireshare, senza path")
    remote_probe.add_argument("--max-items", type=int, choices=(1,), required=True, help="fisso a un elemento")
    remote_probe.add_argument("--max-local-bytes", type=int, choices=(16 * 1024 * 1024,),
                              required=True, help="fisso a 16 MiB per ID candidato")
    remote_probe.add_argument("--timeout-seconds", type=float, default=10.0,
                              help="timeout per richiesta, massimo 10 secondi")
    remote_probe.add_argument("--candidate-position", type=int, choices=range(1, 7), default=1,
                              help="posizione 1–6 nell'ordinamento BINARY dei video idonei; non è un cursore stabile")
    remote_unique = commands.add_parser(
        "remote-unique-probe", help="un gruppo SHA locale distinto; singolo controllo Fireshare GET-only",
    )
    remote_unique.add_argument("--live-read-only", action="store_true", required=True,
                               help="abilita esplicitamente solo GET Fireshare (nessun upload/modifica)")
    remote_unique.add_argument("--database", type=Path, required=True, help="database R1 esistente")
    remote_unique.add_argument("--endpoint", required=True, help="origine HTTPS Fireshare, senza path")
    remote_unique.add_argument("--max-items", type=int, choices=(1,), required=True, help="fisso a un elemento")
    remote_unique.add_argument("--max-local-bytes", type=int, choices=(16 * 1024 * 1024,),
                               required=True, help="fisso a 16 MiB per ID candidato")
    remote_unique.add_argument("--timeout-seconds", type=float, default=10.0,
                               help="timeout per richiesta, massimo 10 secondi")
    remote_unique.add_argument("--candidate-position", type=int, choices=range(1, 7), default=None,
                               help="gruppo SHA video 1–6 in ordine BINARY; non è un cursore stabile")
    remote_unique.add_argument("--next-unobserved", action="store_true",
                               help="sceglie il primo gruppo video senza osservazioni per endpoint; richiede --record-observation")
    remote_unique.add_argument(
        "--record-observation", action="store_true",
        help="scrive una sola osservazione sanificata nel journal SQLite v7 (nessun upload)",
    )
    positive_control = commands.add_parser(
        "remote-positive-control",
        help="verifica GET-only un video; richiede watch link e token con prompt nascosti",
    )
    positive_control.add_argument("--live-read-only", action="store_true", required=True,
                                  help="abilita esplicitamente solo GET Fireshare")
    positive_control.add_argument("--endpoint", required=True, help="origine HTTPS Fireshare, senza path")
    positive_control.add_argument("--max-items", type=int, choices=(1,), required=True,
                                  help="fisso a un solo ID video")
    positive_control.add_argument("--timeout-seconds", type=float, default=10.0,
                                  help="timeout per richiesta, massimo 10 secondi")
    plan = commands.add_parser("plan", help="anteprima locale non vincolante; nessuna verifica remota")
    plan.add_argument("--volume-id", default=None, help="limita a una sorgente")
    plan.add_argument("--database", type=Path, default=None, help="database SQLite (default: Application Support)")
    plan.add_argument("--deduplicated-summary", action="store_true",
                      help="riepilogo aggregato un rappresentante per SHA-256; sola lettura")
    run = commands.add_parser("run", help="scansiona e verifica contenuti localmente; nessuna rete")
    run.add_argument("--volume-id", required=True, help="ID stabile della sorgente già registrata")
    run.add_argument("--local-only", action="store_true", required=True,
                     help="consente solo scansione/hash locali; upload e rete disabilitati")
    run.add_argument("--database", type=Path, default=None, help="database SQLite (default: Application Support)")
    run.add_argument("--max-hash-files", type=_positive_limit, default=None,
                     help="limita i nuovi tentativi di hash in questa esecuzione")
    run.add_argument("--max-hash-bytes", type=_positive_limit, default=None,
                     help="limita i byte dichiarati dei nuovi file hashati in questa esecuzione")
    run.add_argument("--summary-only", action="store_true",
                     help="stampa solo conteggi aggregati, senza identificatori o dettagli per file")
    args = parser.parse_args(argv)

    if args.command == "remote-positive-control":
        try:
            validate_probe_arguments(
                endpoint=args.endpoint, max_items=args.max_items, timeout_seconds=args.timeout_seconds,
            )
            if not sys.stdin.isatty():
                raise FireshareProbeError("authentication", "tty_required")
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    watch_url = getpass.getpass("Fireshare watch link (input hidden): ")
            except Exception:
                raise FireshareProbeError("reference", "watch_prompt_failed") from None
            if not watch_url:
                raise FireshareProbeError("reference", "watch_link_required")
            validate_remote_watch_link(watch_url, args.endpoint)
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    token = getpass.getpass("Fireshare access token (input hidden): ")
            except Exception:
                raise FireshareProbeError("authentication", "token_prompt_failed") from None
            if not token:
                raise FireshareProbeError("authentication", "token_required")
            session = requests.Session()
            try:
                result = probe_known_remote_video(
                    endpoint=args.endpoint, access_token=token, watch_url=watch_url, session=session,
                    max_items=args.max_items, timeout_seconds=args.timeout_seconds,
                )
            finally:
                session.close()
            print(json.dumps({
                "stage": result.stage, "result": result.outcome,
                "capability_state": result.capability_state, "lookup_state": result.lookup_state,
                "privacy": "unverified", "local_candidate_ready": False,
                "exact_content_verified": False, "upload_authorized": False,
                "error_code": result.error_code,
            }, sort_keys=True))
            return 0 if result.outcome in {
                "remote_reference_present_at_check_time", "reported_absent_at_check_time",
            } else 2
        except FireshareProbeError as error:
            print(json.dumps({
                "stage": error.stage, "result": "indeterminate", "error_code": error.error_code,
                "privacy": "unverified", "local_candidate_ready": False,
                "exact_content_verified": False, "upload_authorized": False,
            }, sort_keys=True))
            return 2
        except Exception:
            print(json.dumps({
                "stage": "probe", "result": "indeterminate", "error_code": "probe_failed",
                "privacy": "unverified", "local_candidate_ready": False,
                "exact_content_verified": False, "upload_authorized": False,
            }, sort_keys=True))
            return 2

    if args.command == "reconcile-batch":
        dry_run = not args.execute
        mode = "dry_run" if dry_run else "execute"

        def batch_error(stage: str, code: str, *, processed: int = 0) -> int:
            print(json.dumps({
                "mode": mode, "stage": stage, "result": "indeterminate",
                "error_code": code, "processed": processed,
                "privacy": "unverified", "exact_content_verified": False,
                "upload_authorized": False,
            }, sort_keys=True))
            return 2

        try:
            if not dry_run and not (args.live_read_only and args.record_observations):
                return batch_error(
                    "arguments", "execute_requires_live_read_only_and_record_observations",
                )
            origin = validate_reconcile_batch_options(
                endpoint=args.endpoint, max_items=args.max_items,
                min_interval_seconds=args.min_interval_seconds,
                timeout_seconds=args.timeout_seconds,
            )
            if dry_run:
                progress = read_reconcile_batch_preflight(
                    database_path=args.database, endpoint=origin,
                    max_items=args.max_items,
                    min_interval_seconds=args.min_interval_seconds,
                    timeout_seconds=args.timeout_seconds,
                )
                print(json.dumps({
                    "mode": "dry_run", "stage": "preflight", "result": "ok",
                    "local_video_groups": progress.local_video_groups,
                    "observed_groups": progress.observed_groups,
                    "never_observed_groups": progress.never_observed_groups,
                    "latest_exists_candidate": progress.latest_exists_candidate,
                    "latest_absent_at_check_time": progress.latest_absent_at_check_time,
                    "latest_indeterminate": progress.latest_indeterminate,
                    "max_items": args.max_items,
                    "min_interval_seconds": args.min_interval_seconds,
                    "timeout_seconds": args.timeout_seconds,
                    "capability_types": "not_checked", "remote_state": "unknown",
                    "privacy": "unverified", "exact_content_verified": False,
                    "upload_authorized": False, "token_required": False,
                }, sort_keys=True))
                return 0
            try:
                validate_existence_observation_target(database_path=args.database)
            except ExistenceObservationError as error:
                return batch_error("observation", error.code)
            with reconcile_batch_lock(args.database):
                progress = read_reconcile_batch_preflight(
                    database_path=args.database, endpoint=origin,
                    max_items=args.max_items,
                    min_interval_seconds=args.min_interval_seconds,
                    timeout_seconds=args.timeout_seconds,
                )
                if progress.never_observed_groups == 0:
                    print(json.dumps({
                        "mode": "execute", "stage": "preflight", "result": "no_candidates",
                        "processed": 0, "max_items": args.max_items,
                        "privacy": "unverified", "exact_content_verified": False,
                        "upload_authorized": False,
                    }, sort_keys=True))
                    return 0
                if not sys.stdin.isatty():
                    return batch_error("authentication", "tty_required")
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("error", getpass.GetPassWarning)
                        token = getpass.getpass("Fireshare access token (input hidden): ")
                except Exception:
                    return batch_error("authentication", "token_prompt_failed")
                if not token:
                    return batch_error("authentication", "token_required")

                def batch_observation_recorder(observation):
                    written = record_existence_observation(
                        database_path=args.database, endpoint=observation.endpoint,
                        content_sha256=observation.content_sha256,
                        media_kind=observation.media_kind,
                        fireshare_id=observation.fireshare_id,
                        result=observation.result, checked_at=observation.checked_at,
                        error_code=observation.error_code,
                    )
                    if not getattr(written, "inserted", False):
                        raise ExistenceObservationError("observation_not_inserted")
                    return written

                session = requests.Session()
                try:
                    result = run_reconcile_batch(
                        endpoint=origin, access_token=token, database_path=args.database,
                        session=session, identity_resolver=resolve_volume_identity,
                        observation_recorder=batch_observation_recorder,
                        max_items=args.max_items,
                        min_interval_seconds=args.min_interval_seconds,
                        timeout_seconds=args.timeout_seconds,
                    )
                finally:
                    session.close()
            payload = {
                "mode": "execute", "stage": "batch", "result": result.state,
                "processed": result.processed,
                "remote_exists_candidate": result.remote_exists_candidate,
                "reported_absent_at_check_time": result.reported_absent_at_check_time,
                "indeterminate": result.indeterminate,
                "stopped_error_code": result.stopped_error_code,
                "privacy": "unverified", "exact_content_verified": False,
                "upload_authorized": False,
            }
            print(json.dumps(payload, sort_keys=True))
            return 0 if result.completed else 2
        except (ReconcileBatchError, FireshareProbeError) as error:
            stage = getattr(error, "stage", "arguments")
            code = getattr(error, "code", getattr(error, "error_code", "batch_failed"))
            return batch_error(stage, code)
        except Exception:
            return batch_error("batch", "batch_failed")

    if args.command == "reconcile-session":
        dry_run = not args.execute
        mode = "dry_run" if dry_run else "execute"

        def session_error(stage: str, code: str, *, processed: int = 0) -> int:
            print(json.dumps({
                "mode": mode, "stage": stage, "result": "stopped",
                "error_code": code, "processed": processed,
                "privacy": "unverified", "exact_content_verified": False,
                "upload_authorized": False,
            }, sort_keys=True))
            return 2

        try:
            if not dry_run:
                if not (args.live_read_only and args.record_observations):
                    return session_error(
                        "arguments", "execute_requires_live_read_only_and_record_observations",
                    )
                if "--max-items" not in argv or "--max-runtime-seconds" not in argv:
                    return session_error("arguments", "execute_requires_explicit_limits")
            origin = validate_reconcile_session_options(
                endpoint=args.endpoint, max_items=args.max_items,
                max_runtime_seconds=args.max_runtime_seconds,
                min_interval_seconds=args.min_interval_seconds,
                timeout_seconds=args.timeout_seconds,
            )
            if dry_run:
                progress = read_reconcile_session_preflight(
                    database_path=args.database, endpoint=origin,
                    max_items=args.max_items,
                    max_runtime_seconds=args.max_runtime_seconds,
                    min_interval_seconds=args.min_interval_seconds,
                    timeout_seconds=args.timeout_seconds,
                )
                print(json.dumps({
                    "mode": "dry_run", "stage": "preflight", "result": "ok",
                    "local_video_groups": progress.local_video_groups,
                    "observed_groups": progress.observed_groups,
                    "never_observed_groups": progress.never_observed_groups,
                    "latest_exists_candidate": progress.latest_exists_candidate,
                    "latest_absent_at_check_time": progress.latest_absent_at_check_time,
                    "latest_indeterminate": progress.latest_indeterminate,
                    "max_items": args.max_items,
                    "max_runtime_seconds": args.max_runtime_seconds,
                    "min_interval_seconds": args.min_interval_seconds,
                    "timeout_seconds": args.timeout_seconds,
                    "capability_types": "not_checked", "remote_state": "unknown",
                    "privacy": "unverified", "exact_content_verified": False,
                    "upload_authorized": False, "token_required": False,
                }, sort_keys=True))
                return 0

            try:
                validate_existence_observation_target(database_path=args.database)
            except ExistenceObservationError as error:
                return session_error("observation", error.code)
            with reconcile_batch_lock(args.database):
                progress = read_reconcile_session_preflight(
                    database_path=args.database, endpoint=origin,
                    max_items=args.max_items,
                    max_runtime_seconds=args.max_runtime_seconds,
                    min_interval_seconds=args.min_interval_seconds,
                    timeout_seconds=args.timeout_seconds,
                )
                if progress.never_observed_groups == 0:
                    print(json.dumps({
                        "mode": "execute", "stage": "preflight", "result": "no_candidates",
                        "processed": 0, "privacy": "unverified",
                        "exact_content_verified": False, "upload_authorized": False,
                    }, sort_keys=True))
                    return 0
                if not sys.stdin.isatty():
                    return session_error("authentication", "tty_required")
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("error", getpass.GetPassWarning)
                        token = getpass.getpass("Fireshare access token (input hidden): ")
                except KeyboardInterrupt:
                    return session_error("interrupted", "interrupted")
                except Exception:
                    return session_error("authentication", "token_prompt_failed")
                if not token:
                    return session_error("authentication", "token_required")

                def session_observation_recorder(observation):
                    written = record_existence_observation(
                        database_path=args.database, endpoint=observation.endpoint,
                        content_sha256=observation.content_sha256,
                        media_kind=observation.media_kind,
                        fireshare_id=observation.fireshare_id,
                        result=observation.result, checked_at=observation.checked_at,
                        error_code=observation.error_code,
                    )
                    if not getattr(written, "inserted", False):
                        raise ExistenceObservationError("observation_not_inserted")
                    return written

                session = requests.Session()
                try:
                    result = run_reconcile_session(
                        endpoint=origin, access_token=token, database_path=args.database,
                        session=session, identity_resolver=resolve_volume_identity,
                        observation_recorder=session_observation_recorder,
                        max_items=args.max_items,
                        max_runtime_seconds=args.max_runtime_seconds,
                        min_interval_seconds=args.min_interval_seconds,
                        timeout_seconds=args.timeout_seconds,
                    )
                finally:
                    session.close()
            print(json.dumps({
                "mode": "execute", "stage": "session", "result": result.state,
                "processed": result.processed,
                "remote_exists_candidate": result.remote_exists_candidate,
                "reported_absent_at_check_time": result.reported_absent_at_check_time,
                "indeterminate": result.indeterminate,
                "elapsed_seconds": round(result.elapsed_seconds, 3),
                "stopped_error_code": result.stopped_error_code,
                "privacy": "unverified", "exact_content_verified": False,
                "upload_authorized": False,
            }, sort_keys=True))
            return 0 if result.completed else 2
        except KeyboardInterrupt:
            return session_error("interrupted", "interrupted")
        except (ReconcileBatchError, FireshareProbeError) as error:
            stage = getattr(error, "stage", "arguments")
            code = getattr(error, "code", getattr(error, "error_code", "session_failed"))
            return session_error(stage, code)
        except Exception:
            return session_error("session", "session_failed")

    if args.command == "remote-unique-probe":
        try:
            candidate_position = args.candidate_position or 1
            if args.next_unobserved and not args.record_observation:
                raise FireshareProbeError("arguments", "next_unobserved_requires_recording")
            if (args.next_unobserved and args.candidate_position is not None
                    and args.candidate_position != 1):
                raise FireshareProbeError("arguments", "candidate_position_conflicts_with_next")
            validate_probe_arguments(
                endpoint=args.endpoint, max_items=args.max_items,
                max_local_bytes=args.max_local_bytes, timeout_seconds=args.timeout_seconds,
                candidate_position=candidate_position,
            )
            try:
                database_exists = args.database.is_file()
            except OSError:
                database_exists = False
            if not database_exists:
                raise FireshareProbeError("arguments", "inventory_unavailable")
            if args.record_observation:
                try:
                    validate_existence_observation_target(database_path=args.database)
                except ExistenceObservationError as error:
                    raise FireshareProbeError("observation", error.code) from None
            lock_context = (reconcile_batch_lock(args.database)
                            if args.record_observation else nullcontext())
            with lock_context:
                if not sys.stdin.isatty():
                    raise FireshareProbeError("authentication", "tty_required")
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("error", getpass.GetPassWarning)
                        token = getpass.getpass("Fireshare access token (input hidden): ")
                except Exception:
                    raise FireshareProbeError("authentication", "token_prompt_failed") from None
                if not token:
                    raise FireshareProbeError("authentication", "token_required")
                def observation_recorder(observation):
                    return record_existence_observation(
                        database_path=args.database, endpoint=observation.endpoint,
                        content_sha256=observation.content_sha256,
                        media_kind=observation.media_kind, fireshare_id=observation.fireshare_id,
                        result=observation.result, checked_at=observation.checked_at,
                        error_code=observation.error_code,
                    )

                session = requests.Session()
                try:
                    result = probe_one_unique_verified_video(
                        endpoint=args.endpoint, access_token=token, database_path=args.database,
                        session=session, identity_resolver=resolve_volume_identity,
                        max_items=args.max_items, max_local_bytes=args.max_local_bytes,
                        timeout_seconds=args.timeout_seconds, candidate_position=candidate_position,
                        observation_recorder=observation_recorder if args.record_observation else None,
                        next_unobserved=args.next_unobserved,
                    )
                finally:
                    session.close()
                payload = {
                    "stage": result.stage, "result": result.outcome,
                    "capability_state": result.capability_state,
                    "lookup_state": result.lookup_state, "privacy": result.privacy,
                    "local_candidate_ready": result.local_candidate_ready,
                    "exact_content_verified": False, "upload_authorized": False,
                    "error_code": result.error_code,
                }
                if args.record_observation:
                    payload["observation_recorded"] = result.observation_recorded is True
                    if result.observation_error_code:
                        payload["observation_error_code"] = result.observation_error_code
                print(json.dumps(payload, sort_keys=True))
                if args.record_observation and result.observation_recorded is not True:
                    return 2
                return 0 if result.outcome in {
                    "remote_exists_candidate", "reported_absent_at_check_time",
                } else 2
        except FireshareProbeError as error:
            error_payload = {"stage": error.stage, "result": "indeterminate",
                             "error_code": error.error_code}
            if args.record_observation:
                error_payload["observation_recorded"] = False
            print(json.dumps(error_payload, sort_keys=True))
            return 2
        except ReconcileBatchError as error:
            error_payload = {"stage": error.stage, "result": "indeterminate",
                             "error_code": error.code}
            if args.record_observation:
                error_payload["observation_recorded"] = False
            print(json.dumps(error_payload, sort_keys=True))
            return 2
        except Exception:
            error_payload = {"stage": "probe", "result": "indeterminate",
                             "error_code": "probe_failed"}
            if args.record_observation:
                error_payload["observation_recorded"] = False
            print(json.dumps(error_payload, sort_keys=True))
            return 2

    if args.command == "remote-probe":
        try:
            validate_probe_arguments(
                endpoint=args.endpoint, max_items=args.max_items,
                max_local_bytes=args.max_local_bytes, timeout_seconds=args.timeout_seconds,
                candidate_position=args.candidate_position,
            )
            if not args.volume_id or args.volume_id != args.volume_id.strip():
                raise FireshareProbeError("arguments", "invalid_volume_id")
            try:
                database_exists = args.database.is_file()
            except OSError:
                database_exists = False
            if not database_exists:
                raise FireshareProbeError("arguments", "inventory_unavailable")
            if not sys.stdin.isatty():
                raise FireshareProbeError("authentication", "tty_required")
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    token = getpass.getpass("Fireshare access token (input hidden): ")
            except Exception:
                raise FireshareProbeError("authentication", "token_prompt_failed") from None
            if not token:
                raise FireshareProbeError("authentication", "token_required")
            session = requests.Session()
            try:
                result = probe_one_verified_video(
                    endpoint=args.endpoint, access_token=token, volume_id=args.volume_id,
                    database_path=args.database, session=session,
                    identity_resolver=resolve_volume_identity, max_items=args.max_items,
                    max_local_bytes=args.max_local_bytes, timeout_seconds=args.timeout_seconds,
                    candidate_position=args.candidate_position,
                )
            finally:
                session.close()
            print(json.dumps({
                "stage": result.stage, "result": result.outcome,
                "capability_state": result.capability_state,
                "lookup_state": result.lookup_state, "privacy": result.privacy,
                "local_candidate_ready": result.local_candidate_ready,
                "exact_content_verified": result.exact_content_verified,
                "upload_authorized": False,
                "error_code": result.error_code,
            }, sort_keys=True))
            return 0 if result.outcome in {"remote_exists_candidate", "reported_absent_at_check_time"} else 2
        except FireshareProbeError as error:
            print(json.dumps({"stage": error.stage, "result": "indeterminate",
                              "error_code": error.error_code}, sort_keys=True))
            return 2
        except Exception:
            print(json.dumps({"stage": "probe", "result": "indeterminate",
                              "error_code": "probe_failed"}, sort_keys=True))
            return 2

    try:
        if args.command == "migrate-v7":
            result = run_v7_migration_workflow(
                args.database, apply=args.apply, backup_dir=args.backup_dir,
            )
            if result.state == "preflight_ready":
                print("PRECHECK PASS: inventario v6 leggibile; nessuna modifica o backup creato.")
                print("Precondizione apply: nessun altro processo Clipper o writer deve usare il database.")
            elif result.state == "already_current":
                print("ALREADY CURRENT: schema v7 valido; nessuna modifica o backup creato.")
            else:
                print(f"MIGRATION PASS: v6→v7; backup SQLite verificato: {result.backup_path}")
                print("integrity_check=ok; schema v7 valido; conteggi preservati; backup mantenuto.")
            print("Conteggi preservati: " + ", ".join(f"{name}={count}" for name, count in result.preserved_counts))
            return 0

        if args.command == "privacy-check":
            try:
                validate_catalog_timeout(args.timeout_seconds)
            except CorrelationError as error:
                print(json.dumps({
                    "result": "indeterminate", "stage": "arguments",
                    "error_code": error.code, "default_video_private": None,
                    "upload_authorized": False,
                }, sort_keys=True))
                return 2
            session = requests.Session()
            try:
                client = FireshareAdminCatalogClient(
                    args.endpoint, session=session, timeout=args.timeout_seconds,
                )
            except CorrelationError as error:
                session.close()
                print(json.dumps({
                    "result": "indeterminate", "stage": "arguments",
                    "error_code": error.code, "default_video_private": None,
                    "upload_authorized": False,
                }, sort_keys=True))
                return 2
            username = _read_keychain_secret("admin_username") if args.use_keychain else None
            password = _read_keychain_secret("admin_password") if args.use_keychain else None
            if username is None or password is None:
                if not sys.stdin.isatty():
                    session.close()
                    print(json.dumps({
                        "result": "indeterminate", "stage": "authentication",
                        "error_code": "tty_required", "default_video_private": None,
                        "upload_authorized": False,
                    }, sort_keys=True))
                    return 2
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("error", getpass.GetPassWarning)
                        username = username or getpass.getpass("Fireshare admin username (input hidden): ")
                        password = password or getpass.getpass("Fireshare admin password (input hidden): ")
                except Exception:
                    session.close()
                    print(json.dumps({
                        "result": "indeterminate", "stage": "authentication",
                        "error_code": "credential_prompt_failed", "default_video_private": None,
                        "upload_authorized": False,
                    }, sort_keys=True))
                    return 2
            if not username or not password:
                session.close()
                print(json.dumps({
                    "result": "indeterminate", "stage": "authentication",
                    "error_code": "credentials_required", "default_video_private": None,
                    "upload_authorized": False,
                }, sort_keys=True))
                return 2
            try:
                client.login(username, password)
                client.verify_admin()
                default_private = client.fetch_default_video_privacy()
            except CorrelationError as error:
                print(json.dumps({
                    "result": "indeterminate", "stage": "privacy_check",
                    "error_code": error.code, "default_video_private": None,
                    "upload_authorized": False,
                }, sort_keys=True))
                return 2
            finally:
                session.close()
            print(json.dumps({
                "result": "ok", "stage": "privacy_check",
                "default_video_private": default_private,
                "endpoint_checked": True,
                "upload_authorized": False,
            }, sort_keys=True))
            return 0

        if args.command == "upload-pilot":
            if args.candidate_index < 0:
                print(json.dumps({
                    "result": "indeterminate", "stage": "arguments",
                    "error_code": "invalid_candidate_index",
                }, sort_keys=True))
                return 2
            if not (0 < args.timeout_seconds <= 60.0):
                print(json.dumps({
                    "result": "indeterminate", "stage": "arguments",
                    "error_code": "invalid_timeout",
                }, sort_keys=True))
                return 2
            if args.execute and not args.live_upload:
                print(json.dumps({
                    "result": "indeterminate", "stage": "arguments",
                    "error_code": "execute_requires_live_upload",
                }, sort_keys=True))
                return 2
            local = read_absent_correlation_snapshot(
                database_path=args.database, endpoint=args.endpoint,
            )
            if not args.execute:
                print("G5 upload-pilot preflight — SQLite v7 read-only; nessuna rete, credenziale o upload.")
                print(f"Gruppi locali absent_at_check: {len(local)}.")
                print("Per eseguire 1 solo upload controllato (con verifica G4 fresca e readback):")
                print(f"  uv run clipper r1 upload-pilot --database <DB> --endpoint <HTTPS> "
                      f"--candidate-index {args.candidate_index} --live-upload --execute")
                return 0
            session = requests.Session()
            try:
                admin_client = FireshareAdminCatalogClient(
                    args.endpoint, session=session, timeout=min(args.timeout_seconds, 10.0),
                )
            except CorrelationError as error:
                session.close()
                print(json.dumps({
                    "result": "indeterminate", "stage": "arguments", "error_code": error.code,
                }, sort_keys=True))
                return 2
            username = _read_keychain_secret("admin_username") if args.use_keychain else None
            password = _read_keychain_secret("admin_password") if args.use_keychain else None
            access_token = _read_keychain_secret("upload_token") if args.use_keychain else None
            if username is None or password is None or access_token is None:
                if not sys.stdin.isatty():
                    session.close()
                    print(json.dumps({
                        "result": "indeterminate", "stage": "authentication", "error_code": "tty_required",
                    }, sort_keys=True))
                    return 2
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("error", getpass.GetPassWarning)
                        username = username or getpass.getpass("Fireshare admin username (input hidden): ")
                        password = password or getpass.getpass("Fireshare admin password (input hidden): ")
                        access_token = access_token or getpass.getpass("Fireshare upload access token (input hidden): ")
                except Exception:
                    session.close()
                    print(json.dumps({
                        "result": "indeterminate", "stage": "authentication",
                        "error_code": "credential_prompt_failed",
                    }, sort_keys=True))
                    return 2
            if not username or not password or not access_token:
                session.close()
                print(json.dumps({
                    "result": "indeterminate", "stage": "authentication",
                    "error_code": "credentials_required",
                }, sort_keys=True))
                return 2
            try:
                with reconcile_batch_lock(args.database):
                    admin_client.login(username, password)
                    admin_client.verify_admin()
                    default_private = admin_client.fetch_default_video_privacy()
                    if default_private is not True:
                        print(json.dumps({
                            "result": "blocked", "stage": "privacy_check",
                            "default_video_private": default_private,
                            "error_code": "privacy_not_private",
                        }, sort_keys=True))
                        return 2
                    remote = admin_client.fetch_catalog()
                    report = correlate_absent_metadata(local, remote)
                    candidates = sorted(
                        (item for item in report.items if item.outcome == "no_metadata_candidate"),
                        key=lambda item: item.local.content_sha256,
                    )
                    if args.candidate_index >= len(candidates):
                        print(json.dumps({
                            "result": "indeterminate", "stage": "selection",
                            "error_code": "candidate_index_out_of_range",
                            "no_metadata_candidate_total": len(candidates),
                        }, sort_keys=True))
                        return 2
                    chosen = candidates[args.candidate_index].local
                    proof = PrivateDefaultProof(
                        endpoint=admin_client._endpoint,
                        provenance="effective_instance_config_readback",
                        reference=f"admin-config:{datetime.now(timezone.utc).isoformat()}",
                        effective_private_default=True,
                    )
                    token_session = requests.Session()
                    try:
                        adapter = FireshareRemoteAdapter(
                            args.endpoint, access_token=access_token,
                            session=token_session,
                            timeout=min(args.timeout_seconds, 10.0),
                        )
                        upload_result = upload_pending_occurrence(
                            volume_id=chosen.volume_id,
                            relative_path=chosen.relative_path,
                            media_kind=FireshareMediaKind.VIDEO,
                            endpoint=args.endpoint,
                            access_token=access_token,
                            adapter=adapter,
                            session=token_session,
                            private_default_proof=proof,
                            database_path=args.database,
                            timeout=args.timeout_seconds,
                        )
                    finally:
                        token_session.close()
                    if upload_result.state is not UploadState.ACCEPTED_NOT_INDEXED or not upload_result.operation_id:
                        print(json.dumps({
                            "result": "stopped", "stage": "upload",
                            "candidate_index": args.candidate_index,
                            "no_metadata_candidate_total": len(candidates),
                            "default_video_private": True,
                            "upload_state": upload_result.state.value,
                            "http_status": upload_result.http_status,
                            "error_code": upload_result.error_code,
                            "operation_recorded": upload_result.operation_id is not None,
                        }, sort_keys=True))
                        return 2
                    reader = FireshareDetailsReader(
                        args.endpoint, session=session, timeout=min(args.timeout_seconds, 10.0),
                    )
                    recon = reconcile_upload_operation(
                        database_path=args.database,
                        operation_id=upload_result.operation_id,
                        reader=reader,
                    )
                    print(json.dumps({
                        "result": "ok", "stage": "upload_pilot",
                        "candidate_index": args.candidate_index,
                        "no_metadata_candidate_total": len(candidates),
                        "default_video_private": True,
                        "upload_state": upload_result.state.value,
                        "http_status": upload_result.http_status,
                        "readback_state": recon.details.state.value,
                        "available": recon.details.available,
                        "private": recon.details.private,
                        "observation_saved": recon.observation_saved,
                        "error_code": recon.details.error_code,
                    }, sort_keys=True))
                    return 0
            except CorrelationError as error:
                print(json.dumps({
                    "result": "indeterminate", "stage": "upload_pilot",
                    "error_code": error.code,
                }, sort_keys=True))
                return 2
            except ReconcileBatchError as error:
                print(json.dumps({
                    "result": "indeterminate", "stage": "lock",
                    "error_code": error.code,
                }, sort_keys=True))
                return 2
            finally:
                session.close()

        if args.command == "upload-batch":
            if not (1 <= args.max_items <= 50):
                print(json.dumps({
                    "result": "indeterminate", "stage": "arguments",
                    "error_code": "invalid_max_items",
                }, sort_keys=True))
                return 2
            if not (0.0 <= args.interval_seconds <= 60.0):
                print(json.dumps({
                    "result": "indeterminate", "stage": "arguments",
                    "error_code": "invalid_interval",
                }, sort_keys=True))
                return 2
            if not (0 < args.timeout_seconds <= 60.0):
                print(json.dumps({
                    "result": "indeterminate", "stage": "arguments",
                    "error_code": "invalid_timeout",
                }, sort_keys=True))
                return 2
            if args.execute and not args.live_upload:
                print(json.dumps({
                    "result": "indeterminate", "stage": "arguments",
                    "error_code": "execute_requires_live_upload",
                }, sort_keys=True))
                return 2
            local = read_absent_correlation_snapshot(
                database_path=args.database, endpoint=args.endpoint,
            )
            if not args.execute:
                print("G5 upload-batch preflight — SQLite v7 read-only; nessuna rete, credenziale o upload.")
                print(f"Gruppi locali absent_at_check: {len(local)}; max_items={args.max_items}.")
                print("Per eseguire il batch sequenziale (con verifica G4 fresca):")
                print(f"  uv run clipper r1 upload-batch --database <DB> --endpoint <HTTPS> "
                      f"--max-items {args.max_items} --use-keychain --live-upload --execute")
                return 0
            session = requests.Session()
            try:
                admin_client = FireshareAdminCatalogClient(
                    args.endpoint, session=session, timeout=min(args.timeout_seconds, 10.0),
                )
            except CorrelationError as error:
                session.close()
                print(json.dumps({
                    "result": "indeterminate", "stage": "arguments", "error_code": error.code,
                }, sort_keys=True))
                return 2
            username = _read_keychain_secret("admin_username") if args.use_keychain else None
            password = _read_keychain_secret("admin_password") if args.use_keychain else None
            access_token = _read_keychain_secret("upload_token") if args.use_keychain else None
            if username is None or password is None or access_token is None:
                if not sys.stdin.isatty():
                    session.close()
                    print(json.dumps({
                        "result": "indeterminate", "stage": "authentication", "error_code": "tty_required",
                    }, sort_keys=True))
                    return 2
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("error", getpass.GetPassWarning)
                        username = username or getpass.getpass("Fireshare admin username (input hidden): ")
                        password = password or getpass.getpass("Fireshare admin password (input hidden): ")
                        access_token = access_token or getpass.getpass("Fireshare upload access token (input hidden): ")
                except Exception:
                    session.close()
                    print(json.dumps({
                        "result": "indeterminate", "stage": "authentication",
                        "error_code": "credential_prompt_failed",
                    }, sort_keys=True))
                    return 2
            if not username or not password or not access_token:
                session.close()
                print(json.dumps({
                    "result": "indeterminate", "stage": "authentication",
                    "error_code": "credentials_required",
                }, sort_keys=True))
                return 2
            token_session = requests.Session()
            try:
                with reconcile_batch_lock(args.database):
                    admin_client.login(username, password)
                    admin_client.verify_admin()
                    default_private = admin_client.fetch_default_video_privacy()
                    if default_private is not True:
                        print(json.dumps({
                            "result": "blocked", "stage": "privacy_check",
                            "default_video_private": default_private,
                            "error_code": "privacy_not_private",
                        }, sort_keys=True))
                        return 2
                    remote = admin_client.fetch_catalog()
                    report = correlate_absent_metadata(local, remote)
                    candidates = sorted(
                        (item for item in report.items if item.outcome == "no_metadata_candidate"),
                        key=lambda item: item.local.content_sha256,
                    )
                    proof = PrivateDefaultProof(
                        endpoint=admin_client._endpoint,
                        provenance="effective_instance_config_readback",
                        reference=f"admin-config:{datetime.now(timezone.utc).isoformat()}",
                        effective_private_default=True,
                    )
                    adapter = FireshareRemoteAdapter(
                        args.endpoint, access_token=access_token,
                        session=token_session,
                        timeout=min(args.timeout_seconds, 10.0),
                    )
                    accepted = 0
                    skipped_duplicate = 0
                    attempted = 0
                    stopped_error_code = None
                    batch_slice = candidates[:args.max_items]
                    for idx, item in enumerate(batch_slice):
                        if idx > 0 and args.interval_seconds > 0:
                            time.sleep(args.interval_seconds)
                        attempted += 1
                        chosen = item.local
                        upload_result = upload_pending_occurrence(
                            volume_id=chosen.volume_id,
                            relative_path=chosen.relative_path,
                            media_kind=FireshareMediaKind.VIDEO,
                            endpoint=args.endpoint,
                            access_token=access_token,
                            adapter=adapter,
                            session=token_session,
                            private_default_proof=proof,
                            database_path=args.database,
                            timeout=args.timeout_seconds,
                        )
                        if upload_result.state is UploadState.ACCEPTED_NOT_INDEXED:
                            accepted += 1
                            print(
                                f"[{attempted}/{len(batch_slice)}] accepted (HTTP {upload_result.http_status})",
                                flush=True,
                            )
                        elif upload_result.state is UploadState.DUPLICATE_CANDIDATE:
                            skipped_duplicate += 1
                            print(
                                f"[{attempted}/{len(batch_slice)}] skipped_duplicate_candidate",
                                flush=True,
                            )
                        else:
                            stopped_error_code = upload_result.error_code or upload_result.state.value
                            print(
                                f"[{attempted}/{len(batch_slice)}] stopped ({stopped_error_code})",
                                flush=True,
                            )
                            break
                    remaining = max(0, len(candidates) - attempted)
                    print(json.dumps({
                        "result": "complete" if stopped_error_code is None else "stopped",
                        "stage": "upload_batch",
                        "default_video_private": True,
                        "no_metadata_candidate_total": len(candidates),
                        "attempted": attempted,
                        "accepted": accepted,
                        "skipped_duplicate": skipped_duplicate,
                        "remaining": remaining,
                        "stopped_error_code": stopped_error_code,
                    }, sort_keys=True))
                    return 0 if stopped_error_code is None else 2
            except CorrelationError as error:
                print(json.dumps({
                    "result": "indeterminate", "stage": "upload_batch",
                    "error_code": error.code,
                }, sort_keys=True))
                return 2
            except ReconcileBatchError as error:
                print(json.dumps({
                    "result": "indeterminate", "stage": "lock",
                    "error_code": error.code,
                }, sort_keys=True))
                return 2
            finally:
                token_session.close()
                session.close()

        if args.command == "organize-plan":
            proposals = plan_organization_from_database(args.database)
            summary = summarize_organize_plan(proposals)
            if args.as_json:
                print(json.dumps({
                    "summary": summary.to_dict(),
                    "items": [item.to_dict() for item in proposals],
                }, indent=2, sort_keys=True))
                return 0
            print("F2 organize-plan — sola lettura SQLite; nessuna rete o modifica.")
            print(
                f"Gruppi video: {summary.total_groups}; "
                f"classificati da filename: {summary.classified_by_filename}; "
                f"unknown (vision/review): {summary.unknown_game}; "
                f"con data stimata: {summary.with_date}."
            )
            if summary.games:
                print("Top giochi:")
                for name, count in summary.games[:15]:
                    print(f"  - {name}: {count}")
            return 0

        if args.command == "organize-review":
            proposals = plan_organization_from_database(args.database)
            existing = load_classifications(args.database)
            pending = [p for p in proposals if p.needs_review and p.content_sha256 not in existing]
            groups = group_unknown_by_folder(pending, depth=args.depth)
            if not args.apply:
                print(
                    f"F2 organize-review (dry-run) — unknown da rivedere: {len(pending)} "
                    f"in {len(groups)} gruppi (depth={args.depth}); già classificati manualmente: {len(existing)}."
                )
                for folder, items in groups:
                    print(f"  - {folder}: {len(items)}")
                if groups:
                    print("Per assegnare il gioco una sola volta per gruppo: aggiungi --apply.")
                return 0
            if not sys.stdin.isatty():
                print("Errore: --apply richiede un terminale interattivo (TTY).", file=sys.stderr)
                return 2
            saved_total = 0
            for folder, items in groups:
                print(f"\nGruppo: {folder} ({len(items)} clip)")
                for sample in items[:3]:
                    print(f"  esempio: {sample.relative_path}")
                answer = input("Gioco per questo gruppo (Invio = salta, 'q' = esci): ").strip()
                if answer.lower() == "q":
                    break
                if not answer:
                    continue
                entries = [(item.content_sha256, answer, "manual_group_review") for item in items]
                saved_total += save_classifications(args.database, entries)
                print(f"  ✓ Salvate {len(entries)} clip come '{answer}'")
            print(f"\nTotale clip classificate e salvate in f2_classifications: {saved_total}.")
            return 0

        if args.command == "reconcile-correlate":
            (
                probe_local_mode, probe_local_start, probe_local_item_count,
                probe_error,
            ) = _resolve_g2b_local_probe_request(args)
            if probe_error is not None:
                print(json.dumps({
                    "result": "indeterminate", "stage": "arguments",
                    "error_code": probe_error,
                    "exact_content_verified": False,
                    "missing_confirmed": False,
                    "privacy": "unverified",
                    "upload_authorized": False,
                }, sort_keys=True))
                return 2
            probe_local_requested = probe_local_mode is not None
            probe_local_batch_requested = probe_local_mode == "batch"
            probe_batch_deadline = (
                time.monotonic() + _G2B_BATCH_MAX_RUNTIME_SECONDS
                if probe_local_batch_requested else None
            )
            if args.execute and not args.live_read_only:
                print(json.dumps({
                    "result": "indeterminate", "stage": "arguments",
                    "error_code": "execute_requires_live_read_only", "upload_authorized": False,
                }, sort_keys=True))
                return 2
            if args.execute:
                try:
                    validate_catalog_timeout(args.timeout_seconds)
                except CorrelationError as error:
                    print(json.dumps({
                        "result": "indeterminate", "stage": "arguments",
                        "error_code": error.code, "upload_authorized": False,
                    }, sort_keys=True))
                    return 2
            try:
                local = read_absent_correlation_snapshot(
                    database_path=args.database, endpoint=args.endpoint,
                )
            except CorrelationError as error:
                print(json.dumps({
                    "result": "indeterminate", "stage": "preflight", "error_code": error.code,
                    "upload_authorized": False,
                }, sort_keys=True))
                return 2
            if not args.execute:
                local_mov = sum(item.extension == "mov" for item in local)
                local_mp4 = sum(item.extension == "mp4" for item in local)
                print("G2-A preflight — SQLite v7 read-only; nessuna rete, credenziale o media.")
                print(f"Gruppi locali absent_at_check: {len(local)}; MOV={local_mov}; "
                      f"MP4={local_mp4}; altri video={len(local) - local_mov - local_mp4}.")
                print("Catalogo remoto: not_fetched. Per eseguire: --live-read-only --execute "
                      "(credenziali admin con prompt nascosto).")
                print("Flag: exact_content_verified=false; missing_confirmed=false; "
                      "privacy=unverified; upload_authorized=false.")
                print("G2-A è solo ranking per revisione: no_metadata_candidate non prova assenza.")
                print("G2-B: comparator offline pronto; metadati locali non caricati; "
                      "catalogo remoto non letto in dry-run.")
                return 0
            session = requests.Session()
            try:
                client = FireshareAdminCatalogClient(
                    args.endpoint, session=session, timeout=args.timeout_seconds,
                )
            except CorrelationError as error:
                session.close()
                print(json.dumps({
                    "result": "indeterminate", "stage": "arguments", "error_code": error.code,
                    "upload_authorized": False,
                }, sort_keys=True))
                return 2
            username = _read_keychain_secret("admin_username") if args.use_keychain else None
            password = _read_keychain_secret("admin_password") if args.use_keychain else None
            if username is None or password is None:
                if not sys.stdin.isatty():
                    session.close()
                    print(json.dumps({
                        "result": "indeterminate", "stage": "authentication",
                        "error_code": "tty_required", "upload_authorized": False,
                    }, sort_keys=True))
                    return 2
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("error", getpass.GetPassWarning)
                        username = username or getpass.getpass("Fireshare admin username (input hidden): ")
                        password = password or getpass.getpass("Fireshare admin password (input hidden): ")
                except Exception:
                    session.close()
                    print(json.dumps({
                        "result": "indeterminate", "stage": "authentication",
                        "error_code": "credential_prompt_failed", "upload_authorized": False,
                    }, sort_keys=True))
                    return 2
            if not username or not password:
                session.close()
                print(json.dumps({
                    "result": "indeterminate", "stage": "authentication",
                    "error_code": "credentials_required", "upload_authorized": False,
                }, sort_keys=True))
                return 2
            try:
                client.login(username, password)
                client.verify_admin()
                remote = client.fetch_catalog()
                quality = summarize_remote_metadata_quality(remote)
                report = correlate_absent_metadata(local, remote)
                probe_enrichment = None
                probe_selected_item = None
                probe_selected_items = ()
                probe_ordered_enriched = ()
                if probe_local_requested:
                    try:
                        allowlist, eligible = _g2b_local_probe_candidates(report)
                        if not eligible:
                            raise LocalMetadataReadError("no_local_probe_candidate")
                        if probe_local_mode == "one":
                            if probe_local_start >= len(eligible):
                                raise LocalMetadataReadError("probe_local_one_index_out_of_range")
                            selected = eligible[probe_local_start]
                            metadata = _g2b_read_local_metadata(
                                selected,
                                database_path=args.database,
                                allowlist=allowlist,
                                timeout_seconds=args.timeout_seconds,
                            )
                            probe_enrichment = enrich_correlated_metadata(report, remote, [metadata])
                            probe_selected_item = next(
                                (item for item in probe_enrichment.items
                                 if item.content_sha256 == selected.local.content_sha256),
                                None,
                            )
                            if probe_selected_item is None:
                                raise CorrelationError("local_probe_comparison_failed")
                            probe_selected_items = (selected,)
                        else:
                            if probe_local_start >= len(eligible):
                                raise LocalMetadataReadError("probe_local_start_index_out_of_range")
                            if probe_local_start + probe_local_item_count > len(eligible):
                                raise LocalMetadataReadError("probe_local_range_out_of_bounds")
                            (
                                probe_enrichment, selected_items, batch_attempted,
                                batch_succeeded,
                            ) = _run_g2b_local_probe_batch(
                                report=report,
                                remote=remote,
                                eligible=eligible,
                                allowlist=allowlist,
                                start_index=probe_local_start,
                                item_count=probe_local_item_count,
                                database_path=args.database,
                                timeout_seconds=args.timeout_seconds,
                                deadline=probe_batch_deadline,
                            )
                            probe_selected_items = tuple(selected_items)
                            enriched_by_sha = {
                                item.content_sha256: item for item in probe_enrichment.items
                            }
                            ordered_enriched = []
                            for selected in probe_selected_items:
                                enriched = enriched_by_sha.get(selected.local.content_sha256)
                                if enriched is None:
                                    raise CorrelationError("local_probe_comparison_failed")
                                ordered_enriched.append(enriched)
                            probe_ordered_enriched = tuple(ordered_enriched)
                    except _LocalProbeBatchFailure as error:
                        print(json.dumps({
                            "result": "indeterminate",
                            "stage": "local_probe_batch",
                            "error_code": error.code,
                            "attempted": error.attempted,
                            "succeeded": error.succeeded,
                            "failed_index": error.failed_index,
                            "completeness": "not_verified",
                            "exact_content_verified": False,
                            "missing_confirmed": False,
                            "privacy": "unverified",
                            "upload_authorized": False,
                        }, sort_keys=True))
                        return 2
                    except (LocalMetadataReadError, CorrelationError) as error:
                        if probe_local_batch_requested:
                            print(json.dumps({
                                "result": "indeterminate",
                                "stage": "local_probe_batch",
                                "error_code": error.code,
                                "attempted": 0,
                                "succeeded": 0,
                                "failed_index": None,
                                "completeness": "not_verified",
                                "exact_content_verified": False,
                                "missing_confirmed": False,
                                "privacy": "unverified",
                                "upload_authorized": False,
                            }, sort_keys=True))
                        else:
                            print(json.dumps({
                                "result": "indeterminate", "stage": "local_probe",
                                "error_code": error.code,
                                "exact_content_verified": False,
                                "missing_confirmed": False,
                                "privacy": "unverified",
                                "upload_authorized": False,
                            }, sort_keys=True))
                        return 2
                    except Exception:
                        if probe_local_batch_requested:
                            print(json.dumps({
                                "result": "indeterminate",
                                "stage": "local_probe_batch",
                                "error_code": "local_probe_batch_failed",
                                "attempted": 0,
                                "succeeded": 0,
                                "failed_index": None,
                                "completeness": "not_verified",
                                "exact_content_verified": False,
                                "missing_confirmed": False,
                                "privacy": "unverified",
                                "upload_authorized": False,
                            }, sort_keys=True))
                        else:
                            print(json.dumps({
                                "result": "indeterminate", "stage": "local_probe",
                                "error_code": "local_probe_failed",
                                "exact_content_verified": False,
                                "missing_confirmed": False,
                                "privacy": "unverified",
                                "upload_authorized": False,
                            }, sort_keys=True))
                        return 2
                summary = report.summary
                print("G2-A correlazione metadata — candidate-only; nessun upload autorizzato.")
                print(f"Gruppi locali absent_at_check: {summary.total_groups}; "
                      f"MOV={summary.local_mov}; MP4={summary.local_mp4}; "
                      f"altri video={summary.local_other_video}.")
                print(f"Catalogo: records={summary.catalog_records}; "
                      "scope=single_unpaginated_GET; completeness=not_verified.")
                print(f"Esiti: possible_metadata_match={summary.possible_metadata_match}; "
                      f"ambiguous={summary.ambiguous}; "
                      f"no_metadata_candidate={summary.no_metadata_candidate}; "
                      f"insufficient_evidence={summary.insufficient_evidence}.")
                print("Flag: exact_content_verified=false; missing_confirmed=false; "
                      "privacy=unverified; upload_authorized=false.")
                print("G2-A non modifica metadati, non legge media e non interpreta un esito "
                      "come assenza o autorizzazione ad upload.")
                print(f"G2-B metadati remoti: records={quality.records}; "
                      f"duration_ok={quality.duration_ok}; "
                      f"duration_unavailable={quality.duration_unavailable}; "
                      f"duration_unknown_zero={quality.duration_unknown_zero}; "
                      f"duration_malformed={quality.duration_malformed}.")
                print(f"G2-B dimensioni/codec remoti: dimensions_ok={quality.dimensions_ok}; "
                      f"dimensions_partial={quality.dimensions_partial}; "
                      f"dimensions_unavailable={quality.dimensions_unavailable}; "
                      f"dimensions_malformed={quality.dimensions_malformed}; "
                      f"codec_ok={quality.codec_ok}; "
                      f"codec_unavailable={quality.codec_unavailable}; "
                      f"codec_malformed={quality.codec_malformed}.")
                if probe_local_batch_requested:
                    enrichment = probe_enrichment.summary
                    print(f"G2-B confronto locale-remoto: computed_for_{batch_succeeded}_review_items; "
                          "completeness=not_verified; candidate-only; exact_content_verified=false; "
                          "missing_confirmed=false; privacy=unverified; upload_authorized=false.")
                    print(f"G2-B batch locale: start_index={probe_local_start}; "
                          f"requested_items={probe_local_item_count}; attempted={batch_attempted}; "
                          f"succeeded={batch_succeeded}; one_file_at_a_time=true; "
                          "local_media_read=true; source_identity_and_fingerprint_verified=true.")
                    print(f"G2-B esiti arricchimento: possible_reviewed={enrichment.possible_reviewed}; "
                          f"ambiguous_reviewed={enrichment.ambiguous_reviewed}; "
                          f"metadata_consistent={enrichment.metadata_consistent}; "
                          f"metadata_conflict_signal={enrichment.metadata_conflict_signal}; "
                          f"metadata_mixed_signal={enrichment.metadata_mixed_signal}; "
                          f"metadata_unknown={enrichment.metadata_unknown}; "
                          f"metadata_not_compared={enrichment.metadata_not_compared}.")
                    for offset, item in enumerate(probe_ordered_enriched):
                        print(f"G2-B batch item: index={probe_local_start + offset}; "
                              f"metadata_outcome={item.metadata_outcome}; "
                              f"duration_signal={item.duration_signal}; "
                              f"resolution_signal={item.resolution_signal}; "
                              f"codec_signal={item.codec_signal}; "
                              f"candidate_count={item.candidate_count}.")
                    print("G2-B limiti: same metadata non prova same bytes; nessuno skip, upload o "
                          "conferma di assenza; valori grezzi durata/risoluzione/codec non pubblicati.")
                elif probe_local_requested:
                    enrichment = probe_enrichment.summary
                    print("G2-B confronto locale-remoto: computed_for_one_review_item; "
                          "candidate-only; exact_content_verified=false; "
                          "missing_confirmed=false; privacy=unverified; upload_authorized=false.")
                    print(f"G2-B probe locale: index={probe_local_start}; "
                          "one_file=true; local_media_read=true; "
                          "source_identity_and_fingerprint_verified=true.")
                    print(f"G2-B esiti arricchimento: possible_reviewed={enrichment.possible_reviewed}; "
                          f"ambiguous_reviewed={enrichment.ambiguous_reviewed}; "
                          f"metadata_consistent={enrichment.metadata_consistent}; "
                          f"metadata_conflict_signal={enrichment.metadata_conflict_signal}; "
                          f"metadata_mixed_signal={enrichment.metadata_mixed_signal}; "
                          f"metadata_unknown={enrichment.metadata_unknown}; "
                          f"metadata_not_compared={enrichment.metadata_not_compared}.")
                    print(f"G2-B segnali metadati: selected_outcome={probe_selected_item.metadata_outcome}; "
                          f"duration_signal={probe_selected_item.duration_signal}; "
                          f"resolution_signal={probe_selected_item.resolution_signal}; "
                          f"codec_signal={probe_selected_item.codec_signal}; "
                          f"candidate_count={probe_selected_item.candidate_count}.")
                    print("G2-B limiti: same metadata non prova same bytes; nessuno skip, upload o "
                          "conferma di assenza; valori grezzi durata/risoluzione/codec non pubblicati.")
                else:
                    print("G2-B confronto locale-remoto: not_computed (metadati locali non caricati); "
                          "comparator offline-only; exact_content_verified=false; "
                          "missing_confirmed=false; privacy=unverified; upload_authorized=false.")
                return 0
            except CorrelationError as error:
                print(json.dumps({
                    "result": "indeterminate", "stage": "catalog", "error_code": error.code,
                    "upload_authorized": False,
                }, sort_keys=True))
                return 2
            except Exception:
                print(json.dumps({
                    "result": "indeterminate", "stage": "catalog",
                    "error_code": "catalog_failed", "upload_authorized": False,
                }, sort_keys=True))
                return 2
            finally:
                session.close()

        if args.command == "reconcile-audit":
            audit = read_reconcile_audit(database_path=args.database, endpoint=args.endpoint)
            print("Audit riconciliazione video — gruppi SHA-256 locali eleggibili; sola lettura SQLite.")
            print(f"Gruppi video locali: {audit.local_video_groups}; osservati per endpoint: "
                  f"{audit.observed_groups}; mai osservati: {audit.never_observed_groups}.")
            print(f"Totale per stato: candidate={sum(item.remote_exists_candidate for item in audit.categories)}; "
                  f"absent_at_check={sum(item.reported_absent_at_check_time for item in audit.categories)}; "
                  f"indeterminate={sum(item.indeterminate for item in audit.categories)}; "
                  f"never={sum(item.never_observed for item in audit.categories)}.")
            print("Ripartizione per estensione locale (mixed = stesso SHA con estensioni diverse):")
            for category in audit.categories:
                print(f"  {category.extension}: gruppi={category.total_groups}; "
                      f"candidate={category.remote_exists_candidate}; "
                      f"absent_at_check={category.reported_absent_at_check_time}; "
                      f"indeterminate={category.indeterminate}; "
                      f"never={category.never_observed}.")
            print("Flag: upload_authorized=false; exact_content_verified=false; privacy=unverified; "
                  "remote_state=unknown; capability_types=not_checked; source_mount_verified=false.")
            print("Nota: la compatibilità server non è verificata; absent vale solo al momento del check; "
                  "candidate è xxh3_128 dei primi 16 MiB, non SHA-256 remoto completo. "
                  "Nessun accesso ai media o rete.")
            return 0

        if args.command == "reconcile-progress":
            summary = read_reconcile_progress(database_path=args.database, endpoint=args.endpoint)
            print("Progress riconciliazione video — gruppi SHA-256 locali eleggibili; sola lettura SQLite.")
            print(f"Gruppi video locali riconosciuti: {summary.local_video_groups}; osservati per endpoint: "
                  f"{summary.observed_groups}; mai osservati: {summary.never_observed_groups}.")
            print(f"Ultimo esito per gruppo: presenti candidati={summary.latest_exists_candidate}; "
                  f"assenza osservata al controllo={summary.latest_absent_at_check_time}; "
                  f"indeterminate={summary.latest_indeterminate}.")
            print("Esito remoto attuale: sconosciuto; tipi supportati lato server: non controllati. "
                  "Le osservazioni xxh3 del prefisso non provano SHA-256 remoto, privacy, "
                  "assenza permanente o autorizzazione upload. Nessun accesso ai media o rete.")
            return 0

        if args.command == "reconcile-status":
            summary = read_existence_observation_summary(database_path=args.database)
            if not summary.initialized:
                print("Osservazioni di esistenza Fireshare: schema v6 o precedente, non inizializzate.")
                print("Nessuna migrazione automatica; lettura SQLite-only, nessuna rete o modifica.")
                return 0
            print("Osservazioni di esistenza Fireshare — storico append-only; sola lettura SQLite.")
            print(f"Totale osservazioni: {summary.total_observations}; candidati esistenti: "
                  f"{summary.remote_exists_candidate}; assenze osservate: "
                  f"{summary.reported_absent_at_check_time}; indeterminate: {summary.indeterminate}.")
            if summary.latest_checked_at:
                print(f"Ultimo controllo registrato (UTC): {summary.latest_checked_at}.")
            print("Questi conteggi non provano identità completa del contenuto, assenza permanente, "
                  "privacy o autorizzazione all'upload.")
            return 0

        if args.command == "duplicates":
            summary = read_local_duplicate_summary(database_path=args.database)
            print("Duplicati locali esatti — SHA-256 completo; solo occorrenze attive; history esclusa.")
            print(f"Occorrenze attive: {summary.active_occurrences}; hash eleggibili: "
                  f"{summary.verified_eligible_occurrences}; verificati da rivedere esclusi: "
                  f"{summary.verified_review_required}; non verificati/senza hash: "
                  f"{summary.unverified_occurrences}; pending import: {summary.pending_import_occurrences}.")
            print(f"Gruppi duplicati: {summary.duplicate_groups}; copie extra: {summary.extra_copies}; "
                  f"gruppi tra sorgenti: {summary.cross_source_groups}.")
            print("Ambito: hash locale esatto; contenuti storici esclusi; stato remoto sconosciuto. "
                  "Nessun accesso alle sorgenti, rete o modifica del database.")
            return 0

        if args.command == "config":
            result = scan_source(args.root, volume_id=args.volume_id, policy=ImportPolicy(args.policy),
                                 database_path=args.database, identity_resolver=resolve_volume_identity)
            mode = "baseline, nessun import dell'esistente" if result.policy == ImportPolicy.BASELINE else "storico"
            baseline_count = sum(entry.disposition == "baseline" for entry in result.entries)
            pending_count = sum(entry.disposition == "pending_import" for entry in result.entries)
            print(f"Sorgente {result.volume_id}: {result.discovered} file inventariati ({mode}; "
                  f"{baseline_count} baseline, {pending_count} pending import); "
                  f"{result.added} nuovi/versioni, {result.unchanged} invariati.")
            print("Identità persistente del volume verificata dal sistema operativo; solo inventario locale, nessun upload.")
            return 0

        if args.command == "run":
            result = run_local_only(
                args.volume_id, database_path=args.database,
                max_hash_files=args.max_hash_files, max_hash_bytes=args.max_hash_bytes,
            )
            if args.summary_only:
                verified = sum(item.newly_verified for item in result.items)
                already = sum(item.already_verified for item in result.items)
                file_deferred = sum(item.outcome == "deferred_hash_file_limit" for item in result.items)
                byte_deferred = sum(item.outcome == "deferred_hash_byte_limit" for item in result.items)
                reviews = sum(item.outcome == "review_required" for item in result.items)
                failures = sum(item.outcome in {"source_unavailable", "source_changed"} for item in result.items)
                failures += int(result.error is not None)
                print("R1 run locale — riepilogo aggregato; nessun accesso remoto/upload.")
                print(f"Scansionati: {result.scanned}; verificati in questa esecuzione: {verified}; "
                      f"già verificati: {already}.")
                print(f"Differiti per budget: {file_deferred + byte_deferred} "
                      f"(limite file: {file_deferred}, limite byte: {byte_deferred}); "
                      f"review: {reviews}; fallimenti: {failures}.")
                if result.error:
                    print("Run non completato: sorgente non disponibile o scansione non stabile; "
                          "dettagli dei file omessi.")
                if failures or reviews:
                    print("Prossimo passo: risolvere disponibilità/review e ripetere il run locale; "
                          "nessun upload è autorizzato da questo esito.")
                elif file_deferred or byte_deferred:
                    print("Prossimo passo: ripetere con gli stessi limiti per continuare dai pending; "
                          "nessun upload eseguito.")
                else:
                    print("Prossimo passo: verifiche locali completate per gli elementi selezionati; "
                          "lo stato remoto resta sconosciuto.")
                return 1 if failures else 0

            policy_name = result.policy.value if result.policy else "unknown"
            print(f"Run locale {result.volume_id} [{policy_name}]: "
                  f"{result.scanned} file scansionati, {result.added} nuovi/versioni; nessuna rete o upload.")
            if result.error:
                print(f"Esito: {result.error}")
                return 1
            for item in result.items[:50]:
                suffix = f" sha256={item.sha256}" if item.sha256 else ""
                remote = " remote=unknown" if item.sha256 else ""
                print(f"{item.relative_path} | {item.outcome}{suffix}{remote}")
            if len(result.items) > 50:
                print(f"... altri {len(result.items) - 50} elementi omessi.")
            item_failures = any(
                item.outcome in {"source_unavailable", "source_changed"} for item in result.items
            )
            return 1 if item_failures else 0

        if args.command == "plan" and args.deduplicated_summary:
            if args.volume_id is not None:
                print("Errore R1: --deduplicated-summary non supporta --volume-id.", file=sys.stderr)
                return 2
            summary = read_local_deduplicated_plan_summary(database_path=args.database)
            print("PIANO LOCALE DEDUPLICATO — snapshot SQLite read-only; nessun accesso alle sorgenti, rete o Fireshare.")
            print(f"Occorrenze attive: {summary.active_occurrences}; eleggibili historic pending import: "
                  f"{summary.eligible_occurrences}.")
            print(f"Contenuti distinti (un rappresentante per SHA-256): {summary.unique_content_groups}; "
                  f"occorrenze locali ridondanti: {summary.redundant_local_occurrences}.")
            print(f"Gruppi duplicati: {summary.duplicate_groups}; gruppi tra sorgenti: {summary.cross_source_groups}.")
            print(f"Escluse: {summary.excluded_review_required} review, {summary.excluded_unverified} non verificate, "
                  f"{summary.excluded_baseline} baseline, {summary.excluded_non_historic} non historic.")
            print("Una sola voce canonica per SHA-256; percorsi, volume ID e hash non sono mostrati.")
            print("Stato remoto sconosciuto; la selezione non prova che il file locale sia immutato né che il contenuto "
                  "sia assente dal server.")
            return 0

        summaries = read_source_status(database_path=args.database, volume_id=args.volume_id)
        if not summaries:
            print("Nessuna sorgente registrata nell'inventario locale.")
            return 0
        if args.command == "status":
            for item in summaries:
                print(f"{item.volume_id} [{item.policy.value}]: {item.total} file; "
                      f"{item.baseline} baseline, {item.pending_import} pending import, "
                      f"{item.verified} hash verificati, {item.unverified} non verificati, "
                      f"{item.review_required} da rivedere.")
            print("Lettura del solo database; sorgenti non scansionate.")
            return 0

        entries = read_local_plan(database_path=args.database, volume_id=args.volume_id)
        total_pending = sum(item.pending_import for item in summaries)
        print("PIANO LOCALE PARZIALE — snapshot SQLite; nessun accesso alle sorgenti, rete o Fireshare.")
        print(f"{total_pending} record pending import; nessuna azione remota determinata.")
        for entry in entries:
            state = "REVIEW" if entry.review_required else entry.verification_state.upper()
            print(f"{entry.volume_id} | {entry.relative_path} | {state}")
        if total_pending > len(entries):
            print(f"... altri {total_pending - len(entries)} record non mostrati (limite preview 50).")
        print("L'hash verificato e l'assenza di review non confermano deduplica remota né autorizzano un upload.")
        return 0
    except MigrationWorkflowError as error:
        print(f"Migrazione R1 non eseguita/completata: {error.code}; verificare backup e stato database.", file=sys.stderr)
        return 2
    except Exception as error:
        if args.command in {"duplicates", "reconcile-status", "reconcile-progress", "reconcile-audit", "reconcile-correlate"} or (args.command == "plan" and args.deduplicated_summary):
            print(f"Errore R1: database non leggibile o schema non valido ({type(error).__name__}); dettagli omessi.", file=sys.stderr)
        elif args.command == "run" and args.summary_only:
            print(f"Errore R1: operazione interrotta ({type(error).__name__}); dettagli omessi.", file=sys.stderr)
        else:
            print(f"Errore R1: {error}", file=sys.stderr)
        return 1

def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) >= 2 and argv[0] == "r1" and argv[1] in {"config", "status", "duplicates", "reconcile-status", "reconcile-progress", "reconcile-audit", "privacy-check", "upload-pilot", "upload-batch", "organize-plan", "organize-review", "reconcile-correlate", "reconcile-batch", "reconcile-session", "migrate-v7", "remote-probe", "remote-unique-probe", "remote-positive-control", "plan", "run", "--help", "-h"}:
        return _r1_main(argv[1:])
    parser = argparse.ArgumentParser(
        description="Clipper — Game Clip Organizer",
        epilog="Inventario locale R1: clipper r1 {config,status,duplicates,reconcile-status,reconcile-progress,reconcile-audit,privacy-check,upload-pilot,upload-batch,organize-plan,organize-review,reconcile-correlate,reconcile-batch,reconcile-session,migrate-v7,remote-probe,remote-unique-probe,remote-positive-control,plan,run} --help",
    )
    parser.add_argument("files", nargs="*", type=Path, metavar="FILE",
                        help="File specifici da processare (solo nome, cercati nell'inbox)")
    parser.add_argument("--config", type=Path, default=None,
                        help="Percorso del file config.yaml (default: cerca in cwd, root del monorepo o cli/)")
    parser.add_argument("--processed-log", type=Path, default=None,
                        help="Percorso esplicito per processed.json (default: da config o cerca in root/cwd)")
    parser.add_argument("--dry-run", action="store_true", help="Simula senza scrivere file")
    parser.add_argument("--list-processed", action="store_true", help="Mostra clip già processate")
    parser.add_argument("--file", "-f", type=Path, nargs="+", metavar="FILE",
                        help="File specifici da processare (alternativa ai positional args)")
    parser.add_argument("--game", "-g", metavar="NOME", help="Forza il nome del gioco (es: \"FC 24\")")
    parser.add_argument("--reprocess", action="store_true", help="Riprocessa clip già nel log (ignora dedup)")
    parser.add_argument("--verbose", "-v", action="store_true", help="Output debug verboso")
    parser.add_argument("--download-posters", action="store_true",
                        help="Scarica poster mancanti per tutti i giochi nella libreria")
    parser.add_argument("--fix", nargs="+", metavar="NOME",
                        help="Correggi nomi gioco: uno o più nomi sbagliati + nome corretto (ultimo). "
                             "Es: --fix \"Fifa 2004\" \"Fifa 2005\" \"EA FC 25\"")
    parser.add_argument("--sync", action="store_true",
                        help="Sincronizza libreria: propaga poster alle stagioni, mergia stagioni anomale")
    parser.add_argument("--from", dest="date_from", metavar="DATA",
                        help="Processa solo clip a partire da questa data (es: 2025-01-15 o 20250115)")
    parser.add_argument("--to", dest="date_to", metavar="DATA",
                        help="Processa solo clip fino a questa data inclusa (es: 2025-03-01 o 20250301)")
    args = parser.parse_args(argv)

    setup_logging(args.verbose)
    log = logging.getLogger("clipper")
    config_path = args.config if args.config is not None else _find_default_config()
    cli_dir = Path(__file__).resolve().parent
    project_root = cli_dir.parent if (cli_dir.parent / "cli").is_dir() else cli_dir

    if args.sync:
        if not config_path.exists():
            log.error("Config non trovata: %s", config_path)
            return 1
        config = load_config(config_path)
        return sync_library(Path(config["paths"]["library"]), config)

    if args.download_posters:
        if not config_path.exists():
            log.error("Config non trovata: %s", config_path)
            return 1
        config = load_config(config_path)
        library_path = Path(config["paths"]["library"])
        game_folders = [f for f in library_path.iterdir() if f.is_dir() and not f.name.startswith(".")]
        log.info("Download poster per %d giochi...", len(game_folders))
        ok = skipped = failed = 0
        for folder in sorted(game_folders):
            if (folder / "poster.jpg").exists():
                skipped += 1
                continue
            if download_game_poster(folder.name, folder, config):
                ok += 1
            else:
                failed += 1
        log.info("Poster: %d scaricati, %d già presenti, %d non trovati", ok, skipped, failed)
        if ok:
            refresh_library(config)
        return 0

    if args.fix:
        if not config_path.exists():
            log.error("Config non trovata: %s", config_path)
            return 1
        config = load_config(config_path)
        library_path = Path(config["paths"]["library"])

        # Costruisce lista di operazioni (wrong_names, correct_name)
        fix_ops: list[tuple[list[str], str]] = []

        # Spec file: --fix specfile.txt
        if len(args.fix) == 1 and Path(args.fix[0]).is_file():
            fix_ops = parse_spec_file(Path(args.fix[0]))
            log.info("Spec file: %d operazioni trovate", len(fix_ops))
        else:
            if len(args.fix) < 2:
                log.error("--fix richiede almeno 2 argomenti: NOME_SBAGLIATO... NOME_CORRETTO")
                return 1
            *wrong_names, new_name = args.fix
            fix_ops = [(wrong_names, new_name)]

        errors = 0
        any_committed = False
        committed_series: set[str] = set()
        batch_stopped = False
        for wrong_patterns, new_name in fix_ops:
            if batch_stopped:
                break
            # Espandi wildcard per ogni pattern
            old_names: list[str] = []
            for pattern in wrong_patterns:
                old_names.extend(expand_pattern(pattern, library_path))

            for old_name in old_names:
                log.info("Fix: '%s' → '%s'", old_name, new_name)
                try:
                    txn = fix_game_name(
                        old_name, new_name, library_path, project_root,
                        config=config, explicit_log_path=args.processed_log,
                    )
                except ProcessedLogError as e:
                    log.error("  Registro non affidabile; nessuna modifica applicata: %s", e)
                    errors += 1
                    batch_stopped = True
                    break
                except FixOperationError as e:
                    errors += 1
                    if e.rollback_result.complete:
                        log.error("  %s", e)
                    else:
                        log.error("  ROLLBACK_INCOMPLETE / MANUAL_RECOVERY_REQUIRED")
                        log.error("  %s", e)
                        batch_stopped = True
                        break
                    continue
                except OSError as e:
                    log.error("  Impossibile preparare il fix, nessuna modifica applicata: %s", e)
                    errors += 1
                    continue

                # Conferma interattiva
                try:
                    answer = input(f"  Confermi '{old_name}' → '{new_name}'? [S/n]: ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    answer = "n"

                if answer in ("", "s", "si", "y", "yes"):
                    try:
                        commit_result = txn.commit()
                    except Exception as e:
                        errors += 1
                        log.error("  COMMIT_INCOMPLETE / MANUAL_RECOVERY_REQUIRED: %s", e)
                        batch_stopped = True
                        break
                    if not commit_result.complete:
                        errors += 1
                        log.error("  COMMIT_INCOMPLETE / MANUAL_RECOVERY_REQUIRED: %s",
                                  commit_result.error_summary())
                        batch_stopped = True
                        break
                    log.info("  Confermato.")
                    any_committed = True
                    committed_series.add(new_name)
                    # Rimuovi poster vecchio e scarica quello del nuovo nome
                    new_folder = library_path / new_name
                    try:
                        for poster in new_folder.glob("**/poster.jpg"):
                            poster.unlink(missing_ok=True)
                        download_game_poster(new_name, new_folder, config)
                    except Exception as e:
                        errors += 1
                        log.error("  Fix confermato ma aggiornamento poster incompleto: %s", e)
                else:
                    rollback_result = txn.rollback()
                    if not rollback_result.complete:
                        errors += 1
                        log.error("  ROLLBACK_INCOMPLETE / MANUAL_RECOVERY_REQUIRED: %s",
                                  rollback_result.error_summary())
                        batch_stopped = True
                        break
                    log.info("  Annullato — ripristino eseguito.")

        if any_committed:
            log.info("Avvio scansione Jellyfin e attendo completamento...")
            completed = trigger_and_wait_scan(config, timeout=300)
            if not completed:
                refresh_library(config)
                log.info("Attendo 30s per completamento scan...")
                time.sleep(30)
            # Refresh per-episodio per forzare rilettura NFO (fix metadati stale post-merge)
            for series_name in committed_series:
                n = refresh_series_episodes(series_name, config)
                if n:
                    log.info("  Refresh NFO: %d episodi aggiornati per '%s'", n, series_name)
            removed = cleanup_empty_seasons(config)
            if removed:
                log.info("Jellyfin: %d stagioni vuote rimosse", removed)
        return 0 if errors == 0 else 1

    if args.list_processed:
        cfg = None
        if config_path.is_file():
            try:
                cfg = load_config(config_path)
            except Exception as e:
                log.debug("Impossibile caricare config per --list-processed: %s", e)
        try:
            entries = list_processed(project_root, config=cfg, explicit_log_path=args.processed_log)
        except ProcessedLogError as e:
            log.error("Errore lettura registro clip processate: %s", e)
            return 1
        if not entries:
            log.info("Nessuna clip processata ancora.")
        else:
            log.info("Clip già processate (%d):", len(entries))
            for e in entries:
                log.info("  • %s → %s [%s]", e.get("filename", "?"), e.get("destination", "?"), e.get("processed_at", "?"))
        return 0

    if not config_path.exists():
        log.error("Config non trovata: %s", config_path)
        return 1

    config = load_config(config_path)

    errors = check_prerequisites(config)
    if errors:
        for err in errors:
            log.error("  • %s", err)
        return 1

    inbox_path = Path(config["paths"]["inbox"])
    _lib_raw = config["paths"].get("library", "")
    library_path = Path(_lib_raw) if _lib_raw and "<" not in _lib_raw else Path("/tmp/clipper_library_unused")

    # Raccoglie file da argomenti posizionali e/o --file
    explicit = list(args.files or []) + list(args.file or [])

    cwd = Path.cwd()

    if explicit:
        video_files = []
        for f in explicit:
            if f.is_absolute():
                target = f
            else:
                # Cerca prima nella cwd, poi nell'inbox
                target = cwd / f
                if not target.exists():
                    target = inbox_path / f
                if not target.exists():
                    matches = list(cwd.rglob(f.name)) or list(inbox_path.rglob(f.name))
                    if not matches:
                        log.error("File non trovato: %s", f)
                        return 1
                    target = matches[0]
                    if len(matches) > 1:
                        log.warning("Trovati %d file con nome '%s', uso: %s", len(matches), f.name, target)
            video_files.append(target)
        log.info("Processo %d file specificati", len(video_files))
    else:
        # Usa la cwd se diversa dall'inbox, altrimenti usa l'inbox
        scan_path = cwd if cwd != inbox_path else inbox_path
        video_files = scan_inbox(scan_path, config["processing"]["supported_extensions"])
        if not video_files and scan_path != inbox_path:
            # Fallback all'inbox se la cwd non ha video
            video_files = scan_inbox(inbox_path, config["processing"]["supported_extensions"])
            scan_path = inbox_path
        if not video_files:
            log.info("Nessun file video trovato in: %s", scan_path)
            return 0
        log.info("Trovati %d file in: %s", len(video_files), scan_path)

    # Filtro per data
    try:
        date_from = _parse_date_arg(args.date_from) if args.date_from else None
        date_to = _parse_date_arg(args.date_to) if args.date_to else None
    except argparse.ArgumentTypeError as e:
        log.error("%s", e)
        return 1
    video_files = _apply_date_filter(video_files, date_from, date_to, log)
    if not video_files:
        log.info("Nessun file nel range di date specificato.")
        return 0

    log_p = _log_path(project_root, config=config, explicit_path=args.processed_log)
    journal_path = log_p.with_name(log_p.name + ".uploads.json")
    fireshare = fireshare_from_config(config, upload_journal_path=journal_path) if not args.dry_run else None
    if fireshare:
        log.info("Fireshare: connesso a %s", config["fireshare"]["url"])
    elif not args.dry_run:
        log.error("Fireshare non configurato o non raggiungibile — impossibile caricare le clip.")
        log.error("Configura 'fireshare' in config.yaml o esegui con --dry-run per simulare.")
        return 1
    else:
        log.warning("Fireshare non configurato — modalità dry-run attiva")

    # Verifica integrità registro locale prima di procedere
    if not args.dry_run:
        try:
            _load_log(log_p)
        except ProcessedLogError as e:
            log.error("Registro di elaborazione non valido o corrotto (%s): %s", log_p, e)
            log.error("Elaborazione interrotta per proteggere l'integrità del registro.")
            return 1

    try:
        dedup = DedupChecker(library_path, project_root, config, fireshare_client=fireshare, explicit_log_path=args.processed_log)
    except ProcessedLogError as e:
        log.error("Errore inizializzazione deduplicazione: %s", e)
        return 1

    results = {"ok": 0, "error": 0, "partial": 0, "dry_run": 0, "skipped": 0}
    vision_enabled = bool(config["models"].get("vision"))

    for i, video_path in enumerate(tqdm(video_files, desc="Clip processate", unit="clip")):
        is_last = i == len(video_files) - 1
        result = process_clip(
            video_path, config, dedup=dedup, fireshare=fireshare,
            dry_run=args.dry_run, vision_keep_loaded=not is_last,
            force_game=args.game or None,
            force_reprocess=args.reprocess,
        )
        results[result["status"]] = results.get(result["status"], 0) + 1

    # Scarica il modello vision dalla RAM (no-op se non era caricato)
    if vision_enabled and not args.dry_run:
        unload_vision_model(config)

    log.info("\n" + "=" * 50)
    log.info("RIEPILOGO:")
    log.info("  ✓ Completate: %d", results.get("ok", 0))
    if results.get("partial", 0) > 0:
        log.info("  ⚠ Parziali:   %d (stato remoto non finalizzato o da verificare)", results.get("partial", 0))
    log.info("  ⏭ Skippate:   %d", results.get("skipped", 0))
    log.info("  ✗ Errori:     %d", results.get("error", 0))
    if args.dry_run:
        log.info("  ~ Dry run:    %d", results.get("dry_run", 0))
    log.info("=" * 50)

    has_failures = (results.get("error", 0) > 0) or (results.get("partial", 0) > 0)
    return 0 if not has_failures else 1


if __name__ == "__main__":
    sys.exit(main())
