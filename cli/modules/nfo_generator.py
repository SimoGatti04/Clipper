"""
Generatore file .nfo in formato Kodi/Jellyfin.
- Episodi:  <episodedetails> (standard Kodi per TV Show library)
- Serie:    <tvshow> (uno per cartella gioco)
"""

import logging
import xml.etree.ElementTree as ET
from pathlib import Path

logger = logging.getLogger(__name__)


def _indent(elem: ET.Element, level: int = 0) -> None:
    indent_str = "\n" + "  " * level
    if len(elem):
        if not elem.text or not elem.text.strip():
            elem.text = indent_str + "  "
        if not elem.tail or not elem.tail.strip():
            elem.tail = indent_str
        for child in elem:
            _indent(child, level + 1)
        if not child.tail or not child.tail.strip():
            child.tail = indent_str
    else:
        if level and (not elem.tail or not elem.tail.strip()):
            elem.tail = indent_str
    if not level:
        elem.tail = "\n"


def _xml_str(root: ET.Element) -> str:
    _indent(root)
    return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + ET.tostring(
        root, encoding="unicode"
    )


def generate_episode_nfo(
    video_path: Path,
    native_metadata: dict,
    title: str,
    episode_num: int,
) -> str:
    """
    Genera l'NFO di un singolo episodio (clip).
    Formato <episodedetails> — compatibile Jellyfin TV Show library.
    """
    root = ET.Element("episodedetails")

    ET.SubElement(root, "lockdata").text = "true"
    ET.SubElement(root, "title").text = title

    game = native_metadata.get("game", "")
    if game:
        ET.SubElement(root, "showtitle").text = game

    ET.SubElement(root, "season").text = "1"
    ET.SubElement(root, "episode").text = str(episode_num)

    date = native_metadata.get("date")
    if date:
        ET.SubElement(root, "aired").text = date.strftime("%Y-%m-%d")

    duration = native_metadata.get("duration_seconds")
    if duration:
        ET.SubElement(root, "runtime").text = str(duration)

    ET.SubElement(root, "original_filename").text = video_path.name

    codec = native_metadata.get("codec")
    width = native_metadata.get("width")
    height = native_metadata.get("height")
    if any([codec, width, height]):
        fileinfo = ET.SubElement(root, "fileinfo")
        streamdetails = ET.SubElement(fileinfo, "streamdetails")
        video_el = ET.SubElement(streamdetails, "video")
        if codec:
            ET.SubElement(video_el, "codec").text = str(codec).lower()
        if width:
            ET.SubElement(video_el, "width").text = str(width)
        if height:
            ET.SubElement(video_el, "height").text = str(height)

    return _xml_str(root)


def generate_tvshow_nfo(game_name: str) -> str:
    """Genera l'NFO della serie (uno per cartella gioco)."""
    root = ET.Element("tvshow")
    ET.SubElement(root, "lockdata").text = "true"
    ET.SubElement(root, "title").text = game_name
    ET.SubElement(root, "plot").text = f"Raccolta di clip di {game_name}."
    return _xml_str(root)


def generate_season_nfo(season_number: int) -> str:
    """
    Genera l'NFO della stagione (uno per cartella Season XX).
    Previene la creazione di 'Stagione sconosciuta' in Jellyfin.
    """
    root = ET.Element("season")
    ET.SubElement(root, "lockdata").text = "true"
    ET.SubElement(root, "seasonnumber").text = str(season_number)
    ET.SubElement(root, "title").text = f"Season {season_number}"
    return _xml_str(root)
