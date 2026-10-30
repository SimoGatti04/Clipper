"""
Gestione file: copia clip + NFO + thumbnail nella libreria Jellyfin (struttura TV Show).

Struttura generata:
  Library/
    Rocket League/
      tvshow.nfo
      Season 01/
        Rocket League S01E01 Titolo 2025-06-25.mov
        Rocket League S01E01 Titolo 2025-06-25.nfo
        Rocket League S01E01 Titolo 2025-06-25-thumb.jpg
"""

import logging
import re
import shutil
from pathlib import Path

from .nfo_generator import generate_tvshow_nfo, generate_season_nfo

logger = logging.getLogger(__name__)

_SEASON_FOLDER = "Season 01"


def _sanitize_name(name: str) -> str:
    """Rimuove caratteri non validi per filesystem."""
    sanitized = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name)
    return sanitized.strip(". ") or "Sconosciuto"


def get_next_episode_number(game_name: str, library_path: Path) -> int:
    """
    Scansiona la cartella Season 01 del gioco e ritorna il prossimo numero episodio.
    Se non esistono ancora episodi, ritorna 1.
    """
    season_folder = library_path / _sanitize_name(game_name) / _SEASON_FOLDER
    if not season_folder.exists():
        return 1

    ep_pattern = re.compile(r"S\d+E(\d+)", re.IGNORECASE)
    max_ep = 0
    for f in season_folder.iterdir():
        if f.is_file() and f.suffix.lower() in {".mov", ".mp4", ".mkv", ".avi", ".m4v"}:
            m = ep_pattern.search(f.stem)
            if m:
                max_ep = max(max_ep, int(m.group(1)))
    return max_ep + 1


def _build_episode_filename(game_name: str, episode_num: int, title: str, date, suffix: str) -> str:
    """Costruisce il nome file episodio: 'Game S01E03 Titolo 2025-06-25.mov'"""
    date_str = date.strftime("%Y-%m-%d") if date else ""
    title_clean = _sanitize_name(title)
    game_clean = _sanitize_name(game_name)

    base = f"{game_clean} S01E{episode_num:02d} {title_clean}"
    if date_str:
        base += f" {date_str}"
    return f"{base}{suffix}"


def _unique_path(path: Path) -> Path:
    """Se il path esiste già, aggiunge suffisso numerico."""
    if not path.exists():
        return path
    counter = 1
    while True:
        candidate = path.parent / f"{path.stem} ({counter}){path.suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def copy_clip_to_library(
    video_path: Path,
    nfo_content: str,
    game_name: str,
    title: str,
    date,
    episode_num: int,
    library_path: Path,
) -> dict:
    """
    Copia il video nella struttura TV Show della libreria Jellyfin.
    Crea tvshow.nfo se non esiste, poi aggiunge l'episodio in Season 01.

    Returns:
        dict con: season_folder, video_dest, nfo_dest, thumb_dest (o None)
    """
    game_folder = library_path / _sanitize_name(game_name)
    season_folder = game_folder / _SEASON_FOLDER
    season_folder.mkdir(parents=True, exist_ok=True)

    # tvshow.nfo (una volta sola per cartella gioco)
    tvshow_nfo = game_folder / "tvshow.nfo"
    if not tvshow_nfo.exists():
        tvshow_nfo.write_text(generate_tvshow_nfo(game_name), encoding="utf-8")
        logger.info("tvshow.nfo creato: %s", tvshow_nfo)

    # season.nfo (una volta sola per cartella stagione — previene 'Stagione sconosciuta')
    season_nfo = season_folder / "season.nfo"
    if not season_nfo.exists():
        season_nfo.write_text(generate_season_nfo(1), encoding="utf-8")
        logger.info("season.nfo creato: %s", season_nfo)

    # Nome file episodio
    ep_filename = _build_episode_filename(game_name, episode_num, title, date, video_path.suffix)
    video_dest = _unique_path(season_folder / ep_filename)
    nfo_dest = video_dest.with_suffix(".nfo")

    # Scrivi NFO
    nfo_dest.write_text(nfo_content, encoding="utf-8")
    logger.info("NFO scritto: %s", nfo_dest)

    # Copia video (preserva originale)
    shutil.copy2(str(video_path), str(video_dest))
    logger.info("Video copiato: %s → %s", video_path.name, video_dest)

    return {
        "game_folder": game_folder,
        "season_folder": season_folder,
        "video_dest": video_dest,
        "nfo_dest": nfo_dest,
    }


def cleanup_temp_frames(temp_dir: Path) -> None:
    """Rimuove i frame temporanei dalla cartella temp."""
    if not temp_dir.exists():
        return
    count = 0
    for f in temp_dir.glob("frame_*.jpg"):
        try:
            f.unlink()
            count += 1
        except OSError as e:
            logger.warning("Impossibile rimuovere %s: %s", f, e)
    logger.debug("Rimossi %d frame da %s", count, temp_dir)
