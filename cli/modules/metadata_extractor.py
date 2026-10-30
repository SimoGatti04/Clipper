"""
Estrazione metadati video: pymediainfo + filename parsing + AI fallback.
Cascata: tag nativi → regex filename → AI → "Sconosciuto"
"""

import re
import logging
from pathlib import Path
from datetime import datetime

try:
    from pymediainfo import MediaInfo
except ImportError:
    MediaInfo = None

logger = logging.getLogger(__name__)


# Regex per pattern comuni nei filename Xbox/PC
# Ogni pattern può avere il gruppo opzionale "desc" per la parte descrittiva
_FILENAME_PATTERNS = [
    # YYYYMMDD_GameName_Description  (es. 20250625_RocketLeague_DoppiaParata)
    re.compile(
        r"^(?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})_(?P<game>[^_]+?)(?:_(?P<desc>.+))?$",
        re.IGNORECASE,
    ),
    # GameName_YYYYMMDD_HH-MM-SS  (trattini nell'orario, es. Xbox Share)
    re.compile(
        r"^(?P<game>.+?)_(?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})_(?P<hour>\d{2})-(?P<minute>\d{2})-(?P<second>\d{2})(?:_(?P<desc>.+))?",
        re.IGNORECASE,
    ),
    # GameName_YYYYMMDD_HHMMSS  (senza separatori nell'orario)
    re.compile(
        r"^(?P<game>.+?)_(?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})_(?P<hour>\d{2})(?P<minute>\d{2})(?P<second>\d{2})(?:_(?P<desc>.+))?",
        re.IGNORECASE,
    ),
    # GameName YYYY-MM-DD HH-MM-SS Description
    re.compile(
        r"^(?P<game>.+?)\s+(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})\s+(?P<hour>\d{2})-(?P<minute>\d{2})-(?P<second>\d{2})(?:\s+(?P<desc>.+))?",
        re.IGNORECASE,
    ),
    # GameName - YYYY.MM.DD - HH.MM.SS
    re.compile(
        r"^(?P<game>.+?)\s*-\s*(?P<year>\d{4})\.(?P<month>\d{2})\.(?P<day>\d{2})\s*-\s*(?P<hour>\d{2})\.(?P<minute>\d{2})\.(?P<second>\d{2})",
        re.IGNORECASE,
    ),
    # GameName YYYY-MM-DD (senza orario)
    re.compile(
        r"^(?P<game>.+?)\s+(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})",
        re.IGNORECASE,
    ),
]

# Tag Xbox noti nei container MP4/MOV
_XBOX_GAME_TAGS = [
    "XboxGameTitle",
    "XboxGameClipTitle",
    "com.microsoft.title",
    "\xa9nam",  # ©nam — titolo generico MP4
    "title",
]



_XBOX_DATE_TAGS = [
    "XboxClipDate",
    "com.microsoft.clipdate",
    # NON includere "encoded_date" / "tagged_date": sono timestamp di encoding,
    # non di registrazione gameplay — il filename date è più accurato.
]


def _strip_username_prefix(raw: str) -> str:
    """
    Se il primo token (separato da _) sembra uno username (contiene sia lettere
    che cifre) e il resto non contiene cifre, rimuove il prefisso.
    Es: "ExampleUser_REMATCH" → "REMATCH"
    """
    parts = raw.split("_", 1)
    if len(parts) == 2:
        first, rest = parts
        if re.search(r"[a-zA-Z]", first) and re.search(r"\d", first) and not re.search(r"\d", rest):
            return rest
    return raw


def _clean_game_name(raw: str) -> str:
    """Normalizza il nome del gioco da filename/tag."""
    # Rimuovi estensioni residue
    raw = re.sub(r"\.\w{2,4}$", "", raw)
    # Split CamelCase: "RocketLeague" → "Rocket League"
    raw = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", raw)
    # Sostituisci underscore/trattini con spazi
    raw = re.sub(r"[_\-]+", " ", raw)
    # Collassa spazi multipli
    raw = re.sub(r"\s+", " ", raw).strip()
    return raw.title() if raw.isupper() or raw.islower() else raw


def _parse_date_from_match(m: re.Match) -> datetime | None:
    try:
        gd = m.groupdict()
        return datetime(
            int(gd["year"]),
            int(gd["month"]),
            int(gd["day"]),
            int(gd.get("hour", 0)),
            int(gd.get("minute", 0)),
            int(gd.get("second", 0)),
        )
    except (ValueError, KeyError):
        return None


def _extract_from_tags(media_info) -> dict:
    """Cerca tag nativi Xbox nel file (pymediainfo)."""
    result = {}
    for track in media_info.tracks:
        track_dict = track.to_data()
        for tag_key in _XBOX_GAME_TAGS:
            val = track_dict.get(tag_key)
            if val and not result.get("game"):
                result["game"] = str(val).strip()
        for tag_key in _XBOX_DATE_TAGS:
            val = track_dict.get(tag_key)
            if val and not result.get("date"):
                # Prova parsing date comuni
                for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y%m%d"):
                    try:
                        raw = str(val).replace("UTC ", "").strip()
                        result["date"] = datetime.strptime(raw[:19], fmt)
                        break
                    except ValueError:
                        continue
    return result


def _clean_title_desc(raw: str) -> str:
    """Normalizza la parte descrittiva del filename come titolo leggibile."""
    raw = re.sub(r"[_\-]+", " ", raw)
    raw = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    return raw.title() if raw.isupper() or raw.islower() else raw


def _extract_from_filename(filename: str) -> dict:
    """Prova i pattern regex sul filename. Ritorna game, date e title (opzionale)."""
    stem = Path(filename).stem
    for pattern in _FILENAME_PATTERNS:
        m = pattern.match(stem)
        if m:
            game_raw = _strip_username_prefix(m.group("game"))
            date = _parse_date_from_match(m)
            result = {
                "game": _clean_game_name(game_raw),
                "date": date,
            }
            try:
                desc = m.group("desc")
                if desc and desc.strip():
                    result["title"] = _clean_title_desc(desc)
            except IndexError:
                pass
            return result
    return {}


def _extract_media_properties(media_info) -> dict:
    """Estrae durata, codec, risoluzione, bitrate."""
    props = {}
    for track in media_info.tracks:
        if track.track_type == "General":
            if track.duration:
                props["duration_ms"] = int(track.duration)
                props["duration_seconds"] = int(track.duration) // 1000
        if track.track_type == "Video":
            props["codec"] = track.codec_id or track.format or "unknown"
            props["width"] = track.width
            props["height"] = track.height
            props["bitrate"] = track.bit_rate
            props["frame_rate"] = track.frame_rate
    return props


def extract_metadata(video_path: Path, config: dict, game_validator=None) -> dict:
    """
    Estrae tutti i metadati per una clip video.
    Ritorna dict con: game, date, duration_seconds, codec, width, height, bitrate, source_filename.
    """
    result = {
        "game": None,
        "title": None,
        "date": None,
        "duration_seconds": None,
        "codec": None,
        "width": None,
        "height": None,
        "bitrate": None,
        "source_filename": video_path.name,
    }

    # 1. pymediainfo
    if MediaInfo is not None:
        try:
            media_info = MediaInfo.parse(str(video_path))
            props = _extract_media_properties(media_info)
            result.update(props)

            tag_data = _extract_from_tags(media_info)
            if tag_data.get("game"):
                candidate = tag_data["game"]
                if game_validator and not game_validator(candidate):
                    logger.info("Tag '%s' scartato dalla validazione AI", candidate)
                else:
                    result["game"] = candidate
                    logger.info("Gioco da tag nativi: %s", result["game"])
            if tag_data.get("date"):
                result["date"] = tag_data["date"]
        except Exception as e:
            logger.warning("pymediainfo fallito: %s", e)
    else:
        logger.warning("pymediainfo non disponibile, salto analisi tag nativi")

    # 2. Regex filename
    fn_data = _extract_from_filename(video_path.name)
    if not result["game"] and fn_data.get("game"):
        candidate = fn_data["game"]
        if game_validator and not game_validator(candidate):
            logger.info("Filename '%s' scartato dalla validazione IGDB", candidate)
        else:
            result["game"] = candidate
            logger.info("Gioco da filename regex: %s", result["game"])
    if fn_data.get("date") and not result["date"]:
        result["date"] = fn_data["date"]
    if fn_data.get("title"):
        result["title"] = fn_data["title"]
        logger.info("Titolo da filename: %s", result["title"])

    # 3. AI fallback (llm_synthesizer viene chiamato dopo, qui usiamo solo parsing base)
    #    Il fallback AI viene gestito nel flusso principale di clipper.py
    #    dopo l'analisi vision, perché il LLM ha già tutte le informazioni.

    # 4. Fallback finale
    if not result["game"]:
        result["game"] = config["processing"]["unknown_game_folder"]
        logger.info("Gioco sconosciuto, uso fallback: %s", result["game"])

    return result
