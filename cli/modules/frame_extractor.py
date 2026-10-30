"""
Estrazione frame da video via FFmpeg.
"""

import logging
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def check_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


def extract_thumbnail(video_path: Path, output_path: Path, resize: int = 672) -> Path | None:
    """
    Estrae un singolo frame dal centro del video come thumbnail.
    Ritorna il path del JPEG o None in caso di errore.
    """
    if not check_ffmpeg():
        return None

    output_path.parent.mkdir(parents=True, exist_ok=True)
    scale = f"scale='if(gt(iw,ih),{resize},-2)':'if(gt(iw,ih),-2,{resize})'"

    cmd = [
        "ffmpeg", "-i", str(video_path),
        "-vf", f"thumbnail,{scale}",
        "-frames:v", "1",
        "-q:v", "2",
        "-loglevel", "error",
        str(output_path),
    ]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            logger.warning("ffmpeg thumbnail errore: %s", result.stderr[:200])
            return None
        return output_path
    except (subprocess.TimeoutExpired, OSError) as e:
        logger.warning("Errore estrazione thumbnail: %s", e)
        return None


def extract_frames(
    video_path: Path,
    output_dir: Path,
    frame_interval_seconds: int = 1,
    resize: int = 672,
) -> list[Path]:
    """
    Estrae frame dal video a intervalli regolari.
    Usato come fallback per il rilevamento del gioco quando filename e metadati non bastano.
    """
    if not check_ffmpeg():
        raise RuntimeError("ffmpeg non trovato. Installalo con: brew install ffmpeg")

    output_dir.mkdir(parents=True, exist_ok=True)
    for old in output_dir.glob("frame_*.jpg"):
        old.unlink()

    scale = f"scale='if(gt(iw,ih),{resize},-2)':'if(gt(iw,ih),-2,{resize})'"
    vf = f"fps=1/{frame_interval_seconds},{scale}"

    cmd = [
        "ffmpeg", "-i", str(video_path),
        "-vf", vf,
        "-q:v", "2",
        "-loglevel", "error",
        str(output_dir / "frame_%04d.jpg"),
    ]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg errore (code {result.returncode}): {result.stderr}")
    except subprocess.TimeoutExpired:
        raise RuntimeError("ffmpeg timeout durante l'estrazione frame")

    frames = sorted(output_dir.glob("frame_*.jpg"))
    logger.info("Estratti %d frame da %s", len(frames), video_path.name)
    return frames


def cleanup_frames(output_dir: Path) -> None:
    for f in output_dir.glob("frame_*.jpg"):
        try:
            f.unlink()
        except OSError:
            pass


def remux_to_mp4(src: Path, dst: Path) -> Path:
    """
    Rimux MOV → MP4 senza re-encoding video (solo audio AAC se necessario).
    Molto veloce, nessuna perdita di qualità video.
    Ritorna dst se completato, altrimenti solleva RuntimeError.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-i", str(src),
        "-c:v", "copy",
        "-c:a", "aac",
        "-movflags", "faststart",
        "-loglevel", "error",
        "-y", str(dst),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg remux fallito: {result.stderr[:200]}")
    return dst
