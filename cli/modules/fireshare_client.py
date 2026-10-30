"""
Client Fireshare — upload video e aggiornamento metadati via API HTTP.

Flusso per ogni clip:
  1. Login → session cookie (Flask-Login)
  2. upload() → POST /api/uploadChunked (chunked multipart)
     → Fireshare chiama scan-video → genera thumbnail automaticamente
  3. _update_metadata_with_retry() → PUT /api/video/details/{video_id}
     → aggiorna titolo e data registrazione
  4. _link_game() → ricerca SteamGridDB + crea GameMetadata + collega al video

Il video_id è calcolato con xxhash xxh64 sui primi 16MB del file,
esattamente come fa Fireshare internamente.
"""

import hashlib
import logging
import math
import re
import time
from datetime import datetime
from pathlib import Path

import requests


def _normalize_stem(s: str) -> str:
    """Normalizza uno stem rimuovendo separatori e portando in minuscolo.
    Permette confronto fuzzy tra nomi file con formattazioni diverse:
    '20240415_FC24_GrazieZobbi' == '2024-04-15_FC24_Grazie_Zobbi-xxxxxx'
    """
    return re.sub(r"[^a-z0-9]", "", s.lower())

logger = logging.getLogger(__name__)

CHUNK_SIZE = 2 * 1024 * 1024  # 2 MB per chunk
_TIMEOUT = 120
_META_RETRIES = 3
_META_RETRY_DELAY = 3  # secondi — attende che scan-video completi


class FireshareClient:

    def __init__(self, base_url: str, username: str, password: str):
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        self._login(username, password)

    def _login(self, username: str, password: str) -> None:
        r = self.session.post(
            f"{self.base_url}/api/login",
            json={"username": username, "password": password},
            timeout=10,
        )
        r.raise_for_status()
        logger.info("Fireshare: autenticato come '%s'", username)

    def upload(
        self,
        video_path: Path,
        upload_filename: str,
        title: str | None = None,
        recorded_at: datetime | None = None,
        game_name: str | None = None,
    ) -> tuple[bool, str | None]:
        """
        Carica un video su Fireshare con il nome upload_filename.
        Dopo l'upload aggiorna titolo, data e collega il gioco.
        Ritorna (True, video_id) se completato con successo, (False, None) in caso di errore.
        """
        file_size = video_path.stat().st_size
        total_chunks = max(1, math.ceil(file_size / CHUNK_SIZE))
        checksum = self._md5_first16mb(video_path)

        logger.info("  Upload Fireshare: %s (%d chunk, %.1f MB)",
                    upload_filename, total_chunks, file_size / 1024 / 1024)

        try:
            with open(video_path, "rb") as f:
                for chunk_part in range(1, total_chunks + 1):
                    chunk_data = f.read(CHUNK_SIZE)
                    r = self.session.post(
                        f"{self.base_url}/api/uploadChunked",
                        files={"blob": ("blob", chunk_data, "application/octet-stream")},
                        data={
                            "chunkPart": str(chunk_part),
                            "totalChunks": str(total_chunks),
                            "checkSum": checksum,
                            "fileName": upload_filename,
                            "fileSize": str(file_size),
                        },
                        timeout=_TIMEOUT,
                    )
                    if r.status_code == 201:
                        logger.info("  Upload completato")
                        break
                    elif r.status_code == 202:
                        continue
                    else:
                        logger.error("  Chunk %d/%d fallito: HTTP %s",
                                     chunk_part, total_chunks, r.status_code)
                        return False, None
        except requests.RequestException as e:
            logger.error("  Upload fallito: %s", e)
            return False, None

        # Calcola video_id (xxhash) — necessario per tutti i passi successivi
        video_id = self._compute_video_id(video_path)
        if not video_id:
            logger.debug("  xxhash non disponibile — salto metadati e game linking")
            return True, None

        # Aggiorna titolo e data (con retry mentre scan-video completa)
        self._update_metadata_with_retry(video_id, title=title, recorded_at=recorded_at)

        # Collega il gioco via SteamGridDB
        if game_name:
            self._link_game(video_id, game_name)

        return True, video_id

    def list_video_info(self) -> tuple[set[str], set[str]]:
        """
        Ritorna (video_ids, path_stems) dei video presenti su Fireshare in un'unica chiamata.
        - video_ids: set di hash xxhash usati come ID interni da Fireshare
        - path_stems: set di stem normalizzati dei path (per match per nome file)
        """
        try:
            r = self.session.get(
                f"{self.base_url}/api/videos",
                params={"sort": "updated_at desc"},
                timeout=15,
            )
            if not r.ok:
                logger.warning("Fireshare /api/videos fallita: HTTP %s", r.status_code)
                return set(), set()
            data = r.json()
            if isinstance(data, dict):
                data = data.get("videos") or data.get("items") or data.get("data") or []
            if not isinstance(data, list) or not data:
                return set(), set()
            if isinstance(data[0], str):
                return set(data), set()

            video_ids: set[str] = set()
            path_stems: set[str] = set()
            for v in data:
                if not isinstance(v, dict):
                    continue
                if vid := v.get("video_id"):
                    video_ids.add(vid)
                if path := v.get("path"):
                    # "uploads/2024-04-15_Game_Title.mp4" → stem normalizzato
                    stem = Path(path).stem          # "2024-04-15_Game_Title"
                    path_stems.add(_normalize_stem(stem))
            return video_ids, path_stems
        except requests.RequestException as e:
            logger.warning("Fireshare /api/videos non raggiungibile: %s", e)
            return set(), set()

    def video_exists(self, video_id: str) -> bool:
        """Verifica se un video esiste ancora su Fireshare (single check)."""
        try:
            r = self.session.get(
                f"{self.base_url}/api/video/details/{video_id}",
                timeout=5,
            )
            return r.ok
        except requests.RequestException:
            return True  # In caso di errore di rete, assumiamo che esista

    # ---------------------------------------------------------------------------
    # Metadati video
    # ---------------------------------------------------------------------------

    def _update_metadata_with_retry(
        self,
        video_id: str,
        title: str | None = None,
        recorded_at: datetime | None = None,
    ) -> None:
        """Riprova l'aggiornamento mentre scan-video completa in background."""
        data: dict = {}
        if title:
            data["title"] = title
        if recorded_at:
            data["recorded_at"] = recorded_at.isoformat()
        if not data:
            return

        for attempt in range(1, _META_RETRIES + 1):
            time.sleep(_META_RETRY_DELAY)
            try:
                r = self.session.put(
                    f"{self.base_url}/api/video/details/{video_id}",
                    json=data,
                    timeout=10,
                )
                if r.ok:
                    logger.debug("  Metadati aggiornati (tentativo %d)", attempt)
                    return
                elif r.status_code == 404:
                    logger.debug("  Video non ancora in DB (tentativo %d/%d)...",
                                 attempt, _META_RETRIES)
                else:
                    logger.debug("  Metadati: HTTP %s (tentativo %d)", r.status_code, attempt)
                    return
            except requests.RequestException as e:
                logger.debug("  Errore metadati tentativo %d: %s", attempt, e)

        logger.debug("  Metadati non aggiornati dopo %d tentativi", _META_RETRIES)

    # ---------------------------------------------------------------------------
    # Game linking
    # ---------------------------------------------------------------------------

    def _link_game(self, video_id: str, game_name: str) -> None:
        """
        Cerca il gioco su SteamGridDB (via Fireshare), crea/trova il GameMetadata,
        poi collega il video al gioco.
        """
        steamgriddb_id, canonical_name = self._search_steamgrid(game_name)
        if not steamgriddb_id:
            logger.debug("  Gioco '%s' non trovato su SteamGridDB", game_name)
            return

        game_id = self._ensure_game(canonical_name, steamgriddb_id)
        if not game_id:
            return

        try:
            r = self.session.post(
                f"{self.base_url}/api/videos/{video_id}/game",
                json={"game_id": game_id},
                timeout=10,
            )
            if r.ok:
                logger.info("  Gioco collegato: %s", canonical_name)
            else:
                logger.debug("  Game link fallito: HTTP %s", r.status_code)
        except requests.RequestException as e:
            logger.debug("  Errore game link: %s", e)

    def _search_steamgrid(self, game_name: str) -> tuple[int | None, str | None]:
        """
        Cerca il gioco su SteamGridDB tramite Fireshare.
        Ritorna (steamgriddb_id, nome_canonico) o (None, None).
        """
        try:
            r = self.session.get(
                f"{self.base_url}/api/steamgrid/search",
                params={"query": game_name},
                timeout=10,
            )
            if not r.ok:
                logger.debug("  SteamGridDB search fallita: HTTP %s", r.status_code)
                return None, None
            results = r.json()
            if not results:
                return None, None
            first = results[0]
            return first.get("id"), first.get("name")
        except requests.RequestException as e:
            logger.debug("  Errore SteamGridDB search: %s", e)
            return None, None

    def _ensure_game(self, name: str, steamgriddb_id: int) -> int | None:
        """
        Crea o recupera il GameMetadata in Fireshare.
        Ritorna il game_id interno (DB) o None in caso di errore.
        """
        try:
            r = self.session.post(
                f"{self.base_url}/api/games",
                json={"name": name, "steamgriddb_id": steamgriddb_id},
                timeout=10,
            )
            if r.ok:
                return r.json().get("id")
            logger.debug("  Creazione game fallita: HTTP %s", r.status_code)
        except requests.RequestException as e:
            logger.debug("  Errore creazione game: %s", e)
        return None

    # ---------------------------------------------------------------------------
    # Utilità
    # ---------------------------------------------------------------------------

    @staticmethod
    def _md5_first16mb(path: Path) -> str:
        """Checksum MD5 per identificare l'upload durante il chunking."""
        h = hashlib.md5()
        with open(path, "rb") as f:
            h.update(f.read(16 * 1024 * 1024))
        return h.hexdigest()

    @staticmethod
    def _compute_video_id(path: Path) -> str | None:
        """
        Calcola il video_id come Fireshare: xxhash xxh64 sui primi 16MB.
        Richiede: pip install xxhash
        """
        try:
            import xxhash
            h = xxhash.xxh64()
            with open(path, "rb") as f:
                h.update(f.read(16 * 1024 * 1024))
            return h.hexdigest()
        except ImportError:
            return None


def from_config(config: dict) -> "FireshareClient | None":
    """Crea un FireshareClient dalla config, ritorna None se non configurato."""
    fs = config.get("fireshare", {})
    url = fs.get("url", "")
    username = fs.get("username", "")
    password = fs.get("password", "")
    if not url or not username or not password:
        return None
    try:
        return FireshareClient(url, username, password)
    except Exception as e:
        logger.warning("Fireshare: impossibile autenticarsi: %s", e)
        return None
