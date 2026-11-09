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
import logging
import re
import shutil
import sys
import time
from datetime import datetime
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Clipper — Game Clip Organizer")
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
    args = parser.parse_args()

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
