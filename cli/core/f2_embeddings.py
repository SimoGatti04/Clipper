"""F2 visual memory, near-duplicate detection, and semantic search via embeddings.

Pure stdlib math/struct + SQLite storage (separate table ``f2_embeddings``,
never modifies F1 inventory tables or schema version). Works with any
OpenAI-compatible ``/embeddings`` server (e.g. MLX / EmbeddingGemma 2 / Ollama)
without model lock-in or hardcoded game rules.
"""
from __future__ import annotations

import base64
import math
import sqlite3
import struct
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import requests


@dataclass(frozen=True)
class EmbeddingRecord:
    content_sha256: str
    model: str
    vector: tuple[float, ...]
    game_label: str | None = None


def _pack_vector(vector: Sequence[float]) -> bytes:
    if not vector:
        raise ValueError("embedding vector cannot be empty")
    return struct.pack(f"<{len(vector)}f", *vector)


def _unpack_vector(blob: bytes, dim: int) -> tuple[float, ...]:
    expected = dim * 4
    if len(blob) != expected:
        raise ValueError("embedding blob size mismatch")
    return struct.unpack(f"<{dim}f", blob)


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or not a:
        raise ValueError("vectors must be non-empty and have equal length")
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b):
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    denom = math.sqrt(norm_a) * math.sqrt(norm_b)
    if denom == 0.0:
        return 0.0
    return dot / denom


def init_embeddings_schema(database_path: str | Path) -> None:
    db_path = Path(database_path).expanduser().resolve()
    con = sqlite3.connect(db_path)
    try:
        con.execute(
            "CREATE TABLE IF NOT EXISTS f2_embeddings ("
            "content_sha256 TEXT NOT NULL, "
            "model TEXT NOT NULL, "
            "dim INTEGER NOT NULL CHECK (dim > 0), "
            "vector_blob BLOB NOT NULL, "
            "game_label TEXT, "
            "updated_at TEXT NOT NULL, "
            "PRIMARY KEY (content_sha256, model)"
            ")"
        )
        con.commit()
    finally:
        con.close()


def save_embedding(
    database_path: str | Path,
    *,
    content_sha256: str,
    model: str,
    vector: Sequence[float],
    game_label: str | None = None,
) -> None:
    init_embeddings_schema(database_path)
    blob = _pack_vector(vector)
    now = datetime.now(timezone.utc).isoformat()
    db_path = Path(database_path).expanduser().resolve()
    con = sqlite3.connect(db_path)
    try:
        con.execute(
            "INSERT INTO f2_embeddings (content_sha256, model, dim, vector_blob, game_label, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(content_sha256, model) DO UPDATE SET "
            "dim = excluded.dim, vector_blob = excluded.vector_blob, "
            "game_label = COALESCE(excluded.game_label, f2_embeddings.game_label), "
            "updated_at = excluded.updated_at",
            (content_sha256, model, len(vector), blob, game_label, now),
        )
        con.commit()
    finally:
        con.close()


def load_embeddings(database_path: str | Path, *, model: str | None = None) -> tuple[EmbeddingRecord, ...]:
    db_path = Path(database_path).expanduser().resolve()
    if not db_path.is_file():
        return ()
    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        has_table = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='f2_embeddings'"
        ).fetchone()
        if not has_table:
            return ()
        if model is None:
            rows = con.execute(
                "SELECT content_sha256, model, dim, vector_blob, game_label FROM f2_embeddings "
                "ORDER BY content_sha256 COLLATE BINARY"
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT content_sha256, model, dim, vector_blob, game_label FROM f2_embeddings "
                "WHERE model = ? ORDER BY content_sha256 COLLATE BINARY",
                (model,),
            ).fetchall()
    finally:
        con.close()
    return tuple(
        EmbeddingRecord(
            content_sha256=row["content_sha256"],
            model=row["model"],
            vector=_unpack_vector(row["vector_blob"], row["dim"]),
            game_label=row["game_label"],
        )
        for row in rows
    )


def match_known_game(
    query_vector: Sequence[float],
    index: Sequence[EmbeddingRecord],
    *,
    min_similarity: float = 0.82,
    exclude_sha256: str | None = None,
) -> tuple[str, float] | None:
    """Return the best matching labeled game above threshold, or None."""
    best_game: str | None = None
    best_score = -1.0
    for record in index:
        if not record.game_label or (exclude_sha256 and record.content_sha256 == exclude_sha256):
            continue
        if len(record.vector) != len(query_vector):
            continue
        score = cosine_similarity(query_vector, record.vector)
        if score > best_score:
            best_score = score
            best_game = record.game_label
    if best_game is not None and best_score >= min_similarity:
        return best_game, best_score
    return None


def find_near_duplicates(
    index: Sequence[EmbeddingRecord],
    *,
    min_similarity: float = 0.95,
) -> list[tuple[str, str, float]]:
    """Find visually similar distinct SHA-256 pairs (e.g. MOV vs MP4 re-encodes)."""
    pairs: list[tuple[str, str, float]] = []
    for i in range(len(index)):
        a = index[i]
        for j in range(i + 1, len(index)):
            b = index[j]
            if a.content_sha256 == b.content_sha256 or len(a.vector) != len(b.vector):
                continue
            score = cosine_similarity(a.vector, b.vector)
            if score >= min_similarity:
                pairs.append((a.content_sha256, b.content_sha256, score))
    pairs.sort(key=lambda item: -item[2])
    return pairs


def search_by_vector(
    query_vector: Sequence[float],
    index: Sequence[EmbeddingRecord],
    *,
    top_k: int = 10,
) -> list[tuple[str, float, str | None]]:
    """Rank indexed clips by cosine similarity to a text or image query vector."""
    scored: list[tuple[str, float, str | None]] = []
    for record in index:
        if len(record.vector) != len(query_vector):
            continue
        scored.append((record.content_sha256, cosine_similarity(query_vector, record.vector), record.game_label))
    scored.sort(key=lambda item: -item[1])
    return scored[: max(0, top_k)]


def cluster_embeddings(
    index: Sequence[EmbeddingRecord],
    *,
    min_similarity: float = 0.85,
) -> list[list[EmbeddingRecord]]:
    """Group visually similar clips into deterministic clusters by centroid cosine similarity.

    Zero external dependencies and zero folder assumptions: works even for
    mixed folders or flat uploads.
    """
    clusters: list[tuple[list[float], list[EmbeddingRecord]]] = []
    for record in index:
        best_idx = -1
        best_score = -1.0
        for idx, (centroid, members) in enumerate(clusters):
            if len(centroid) != len(record.vector):
                continue
            score = cosine_similarity(record.vector, centroid)
            if score > best_score:
                best_score = score
                best_idx = idx
        if best_idx >= 0 and best_score >= min_similarity:
            centroid, members = clusters[best_idx]
            n = len(members)
            new_centroid = [(c * n + v) / (n + 1) for c, v in zip(centroid, record.vector)]
            members.append(record)
            clusters[best_idx] = (new_centroid, members)
        else:
            clusters.append((list(record.vector), [record]))
    grouped = [members for _, members in clusters]
    grouped.sort(key=lambda members: -len(members))
    return grouped


def fetch_embedding_openai_compatible(
    *,
    base_url: str,
    model: str,
    input_value: str | Path,
    api_key: str = "",
    timeout: float = 30.0,
) -> tuple[float, ...]:
    """Request one embedding vector from any OpenAI-compatible /embeddings endpoint.

    If ``input_value`` is a Path, encodes the image as a JPEG/PNG data-URL.
    """
    payload_input: Any
    if isinstance(input_value, Path):
        mime = "image/png" if input_value.suffix.lower() == ".png" else "image/jpeg"
        b64 = base64.b64encode(input_value.read_bytes()).decode()
        payload_input = f"data:{mime};base64,{b64}"
    else:
        payload_input = str(input_value)

    headers = {"Content-Type": "application/json"}
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"

    url = f"{base_url.rstrip('/')}/embeddings"
    resp = requests.post(
        url,
        json={"model": model, "input": payload_input},
        headers=headers,
        timeout=timeout,
    )
    resp.raise_for_status()
    body = resp.json()
    vec = body["data"][0]["embedding"]
    if not isinstance(vec, list) or not vec:
        raise ValueError("invalid embedding response")
    return tuple(float(v) for v in vec)
