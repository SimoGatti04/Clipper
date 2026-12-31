"""F2 local organization planner — generic filename/folder parsing only.

Read-only over SQLite v7: never touches media files, databases, or network.
Contains NO hardcoded gamertags, folder-to-game mappings, or game alias lists.
Items without a clear generic filename signal stay ``unknown`` (``needs_review=True``)
for IGDB validation, Ollama vision detection, or manual review.
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if __package__ and __package__.startswith("cli."):
    from ..modules.metadata_extractor import _extract_from_filename
else:
    from modules.metadata_extractor import _extract_from_filename

_VIDEO_EXTENSIONS = ("m4v", "mov", "mp4", "webm")

_ITALIAN_MONTHS = {
    "gennaio": 1, "febbraio": 2, "marzo": 3, "aprile": 4,
    "maggio": 5, "giugno": 6, "luglio": 7, "agosto": 8,
    "settembre": 9, "ottobre": 10, "novembre": 11, "dicembre": 12,
}
_ITALIAN_DATE_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s+(" + "|".join(_ITALIAN_MONTHS) + r")\s+(20\d{2})(?!\d)",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"(?<!\d)(20\d{2})[-_](0[1-9]|1[0-2])[-_](0[1-9]|[12]\d|3[01])(?!\d)")
_UNDERSCORE_CLIP_RE = re.compile(
    r"^(?P<game>.+?)[®™]?\s*[-_]\s*(?P<y>20\d{2})[-_](?P<m>\d{2})[-_](?P<d>\d{2})(?:[-_]\d{2}[-_]\d{2}[-_]\d{2})?$"
)


def _clean_label(raw: str | None) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.replace("®", "").replace("™", "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or None


def _extract_folder_date(relative_path: str) -> str | None:
    parent = str(Path(relative_path).parent).replace("\\", "/")
    if parent == ".":
        return None
    iso = _ISO_DATE_RE.search(parent)
    if iso:
        return f"{iso.group(1)}-{iso.group(2)}-{iso.group(3)}"
    match = _ITALIAN_DATE_RE.search(parent)
    if not match:
        return None
    day, month_name, year = int(match.group(1)), match.group(2).lower(), int(match.group(3))
    month = _ITALIAN_MONTHS.get(month_name)
    if month is None or not (1 <= day <= 31):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


@dataclass(frozen=True)
class OrganizeProposal:
    content_sha256: str
    volume_id: str
    relative_path: str
    game: str | None
    game_source: str
    date_iso: str | None
    date_source: str
    suggested_title: str
    needs_review: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "content_sha256": self.content_sha256,
            "volume_id": self.volume_id,
            "relative_path": self.relative_path,
            "game": self.game,
            "game_source": self.game_source,
            "date_iso": self.date_iso,
            "date_source": self.date_source,
            "suggested_title": self.suggested_title,
            "needs_review": self.needs_review,
        }


@dataclass(frozen=True)
class OrganizeSummary:
    total_groups: int
    classified_by_filename: int
    unknown_game: int
    with_date: int
    games: tuple[tuple[str, int], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_groups": self.total_groups,
            "classified_by_filename": self.classified_by_filename,
            "unknown_game": self.unknown_game,
            "with_date": self.with_date,
            "games": {name: count for name, count in self.games},
        }


def build_proposal(
    *,
    content_sha256: str,
    volume_id: str,
    relative_path: str,
) -> OrganizeProposal:
    filename = Path(relative_path).name
    stem = Path(filename).stem
    extracted = _extract_from_filename(filename)

    game = _clean_label(extracted.get("game"))
    game_source = "filename_pattern" if game is not None else "unknown"

    parsed_date = extracted.get("date")
    date_iso = parsed_date.strftime("%Y-%m-%d") if parsed_date is not None else None
    date_source = "estimated_from_filename" if date_iso is not None else "unknown"

    if game is None or date_iso is None:
        m_clip = _UNDERSCORE_CLIP_RE.match(stem)
        if m_clip:
            if game is None:
                game = _clean_label(m_clip.group("game"))
                if game is not None:
                    game_source = "filename_pattern"
            if date_iso is None:
                date_iso = f"{m_clip.group('y')}-{m_clip.group('m')}-{m_clip.group('d')}"
                date_source = "estimated_from_filename"

    if date_iso is None:
        folder_date = _extract_folder_date(relative_path)
        if folder_date is not None:
            date_iso = folder_date
            date_source = "estimated_from_folder"

    raw_title = extracted.get("title")
    title_desc = _clean_label(raw_title)
    if game and date_iso and title_desc:
        suggested_title = f"{game} — {title_desc} ({date_iso})"
    elif game and date_iso:
        suggested_title = f"{game} — {date_iso}"
    elif game and title_desc:
        suggested_title = f"{game} — {title_desc}"
    elif game:
        suggested_title = game
    else:
        suggested_title = stem

    return OrganizeProposal(
        content_sha256=content_sha256,
        volume_id=volume_id,
        relative_path=relative_path,
        game=game,
        game_source=game_source,
        date_iso=date_iso,
        date_source=date_source,
        suggested_title=suggested_title,
        needs_review=game is None,
    )


def plan_organization_from_database(database_path: str | Path) -> tuple[OrganizeProposal, ...]:
    db_path = Path(database_path).expanduser().resolve()
    if not db_path.is_file():
        raise FileNotFoundError("inventory database not found")
    connection = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        suffixes = tuple(f"*.{ext}" for ext in _VIDEO_EXTENSIONS)
        predicates = " OR ".join("lower(o.relative_path) GLOB ?" for _ in suffixes)
        rows = connection.execute(
            "WITH eligible AS ("
            "SELECT o.content_sha256 AS content_sha256, o.volume_id AS volume_id, "
            "o.relative_path AS relative_path, ROW_NUMBER() OVER ("
            "PARTITION BY o.content_sha256 ORDER BY o.volume_id COLLATE BINARY, "
            "o.relative_path COLLATE BINARY) AS rank "
            "FROM occurrences o JOIN sources s ON s.volume_id = o.volume_id "
            "WHERE s.policy = 'historic' AND o.disposition = 'pending_import' "
            "AND o.verification_state = 'verified' AND o.review_required = 0 "
            "AND o.content_sha256 IS NOT NULL "
            f"AND ({predicates})"
            ") SELECT content_sha256, volume_id, relative_path "
            "FROM eligible WHERE rank = 1 "
            "ORDER BY content_sha256 COLLATE BINARY",
            suffixes,
        ).fetchall()
    finally:
        connection.close()

    return tuple(
        build_proposal(
            content_sha256=row["content_sha256"],
            volume_id=row["volume_id"],
            relative_path=row["relative_path"],
        )
        for row in rows
    )


def summarize_organize_plan(proposals: tuple[OrganizeProposal, ...] | list[OrganizeProposal]) -> OrganizeSummary:
    games: Counter[str] = Counter()
    with_date = 0
    for item in proposals:
        if item.game is not None:
            games[item.game] += 1
        if item.date_iso is not None:
            with_date += 1
    ranked = tuple(sorted(games.items(), key=lambda pair: (-pair[1], pair[0].lower())))
    classified = sum(games.values())
    total = len(proposals)
    return OrganizeSummary(
        total_groups=total,
        classified_by_filename=classified,
        unknown_game=total - classified,
        with_date=with_date,
        games=ranked,
    )


def group_key_for_path(relative_path: str, *, depth: int = 2) -> str:
    """Generic parent-folder grouping key with zero hardcoded folder names."""
    parts = Path(relative_path).parent.parts
    if not parts or parts == (".",):
        return "<root>"
    return "/".join(parts[: max(1, depth)])


def group_unknown_by_folder(
    proposals: tuple[OrganizeProposal, ...] | list[OrganizeProposal],
    *,
    depth: int = 2,
) -> tuple[tuple[str, tuple[OrganizeProposal, ...]], ...]:
    """Group ``needs_review`` proposals by generic parent folder, largest first."""
    buckets: dict[str, list[OrganizeProposal]] = defaultdict(list)
    for item in proposals:
        if item.needs_review:
            buckets[group_key_for_path(item.relative_path, depth=depth)].append(item)
    return tuple(
        sorted(
            ((folder, tuple(items)) for folder, items in buckets.items()),
            key=lambda pair: (-len(pair[1]), pair[0].lower()),
        )
    )


def init_classifications_schema(database_path: str | Path) -> None:
    db_path = Path(database_path).expanduser().resolve()
    con = sqlite3.connect(db_path)
    try:
        con.execute(
            "CREATE TABLE IF NOT EXISTS f2_classifications ("
            "content_sha256 TEXT PRIMARY KEY, "
            "game TEXT NOT NULL, "
            "source TEXT NOT NULL, "
            "updated_at TEXT NOT NULL"
            ")"
        )
        con.commit()
    finally:
        con.close()


def save_classifications(
    database_path: str | Path,
    entries: list[tuple[str, str, str]],
) -> int:
    """Persist (content_sha256, game, source) rows in ``f2_classifications``."""
    if not entries:
        return 0
    init_classifications_schema(database_path)
    now = datetime.now(timezone.utc).isoformat()
    db_path = Path(database_path).expanduser().resolve()
    con = sqlite3.connect(db_path)
    try:
        con.executemany(
            "INSERT INTO f2_classifications (content_sha256, game, source, updated_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(content_sha256) DO UPDATE SET "
            "game = excluded.game, source = excluded.source, updated_at = excluded.updated_at",
            [(sha, game.strip(), source, now) for sha, game, source in entries if game.strip()],
        )
        con.commit()
    finally:
        con.close()
    return len(entries)


def load_classifications(database_path: str | Path) -> dict[str, tuple[str, str]]:
    """Return {content_sha256: (game, source)} from ``f2_classifications``."""
    db_path = Path(database_path).expanduser().resolve()
    if not db_path.is_file():
        return {}
    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        has_table = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='f2_classifications'"
        ).fetchone()
        if not has_table:
            return {}
        rows = con.execute(
            "SELECT content_sha256, game, source FROM f2_classifications"
        ).fetchall()
    finally:
        con.close()
    return {row[0]: (row[1], row[2]) for row in rows}