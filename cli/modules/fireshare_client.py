"""
Client Fireshare — upload video e aggiornamento metadati via API HTTP.

Flusso per ogni clip:
  1. Login → session cookie (Flask-Login)
  2. upload() → POST /api/uploadChunked (chunked multipart)
     → Fireshare chiama scan-video → genera thumbnail automaticamente
  3. _wait_for_indexing() → verifica che il video sia indicizzato (non solo accepted)
  4. _update_metadata_with_retry() → PUT /api/video/details/{video_id}
     → aggiorna titolo e data registrazione
  5. _link_game() → ricerca SteamGridDB + crea GameMetadata + collega al video

Il video_id è calcolato con xxhash xxh3_128 sui primi 16MB del file
effettivamente caricato, esattamente come fa Fireshare 1.9.0 internamente.
"""

import json
import logging
import math
import os
import re
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator

import requests

def _normalize_stem(s: str) -> str:
    """Normalizza uno stem rimuovendo separatori e portando in minuscolo.
    Permette confronto fuzzy tra nomi file con formattazioni diverse:
    '20240415_FC24_GrazieZobbi' == '2024-04-15_FC24_Grazie_Zobbi-xxxxxx'
    """
    return re.sub(r"[^a-z0-9]", "", s.lower())

logger = logging.getLogger(__name__)


@contextmanager
def _file_lock(path: Path):
    """Cross-process advisory lock for local Fireshare state."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock_file:
        if os.name == "nt":
            import msvcrt
            lock_file.seek(0)
            if lock_file.read(1) == b"":
                lock_file.write(b"0")
                lock_file.flush()
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _atomic_json_write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as f:
            temp_path = Path(f.name)
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, path)
        if os.name != "nt":
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    except Exception:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise


CHUNK_SIZE = 2 * 1024 * 1024  # 2 MB per chunk
_TIMEOUT = 120
_META_RETRIES = 5
_META_RETRY_DELAY = 2  # secondi — attende che scan-video completi


@dataclass
class UploadOutcome:
    """Risultato dettagliato dell'operazione di upload su Fireshare.
    Supporta unpacking a tupla (ok, video_id) per backward compatibility.
    """
    ok: bool
    video_id: str | None = None
    status: str = "ok"  # "ok" | "partial" | "error"
    indexed: bool = False
    metadata_updated: bool = False
    game_linked: bool = False
    error: str | None = None
    http_status: int | None = None
    accepted: bool = False  # HTTP 201 sul completamento dell'upload chunked
    already_present: bool = False  # duplicato Fireshare verificato e finalizzato senza nuovo asset
    failure_stage: str | None = None  # Stable, non-sensitive cause for partial outcomes.

    def __iter__(self) -> Iterator:
        """Consente ."""
        return iter((self.ok, self.video_id))


class FireshareClient:

    def __init__(self, base_url: str, username: str, password: str, upload_journal_path: Path | None = None):
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        self.upload_journal_path = Path(upload_journal_path) if upload_journal_path else None
        self.last_list_success: bool = True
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
    ) -> UploadOutcome:
        """
        Carica un video su Fireshare con il nome upload_filename.
        Dopo l'upload verifica indicizzazione, aggiorna titolo, data e collega il gioco.
        Ritorna UploadOutcome (che supporta anche tuple unpacking (ok, video_id)).
        """
        try:
            file_size = video_path.stat().st_size
        except OSError as e:
            logger.error("Impossibile leggere file %s: %s", video_path, e)
            return UploadOutcome(ok=False, status="error", error=f"File non leggibile: {e}")

        # Pre-calcola video_id (xxh3_128) PRIMA del transfer (fail-closed se fallisce o manca xxhash)
        video_id = self._compute_video_id(video_path)
        if not video_id:
            msg = "xxhash (xxh3_128) non disponibile o calcolo hash fallito — upload interrotto (fail-closed)"
            logger.error("  %s", msg)
            return UploadOutcome(ok=False, status="error", error=msg)

        total_chunks = max(1, math.ceil(file_size / CHUNK_SIZE))
        if self.upload_journal_path is None:
            return UploadOutcome(ok=False, video_id=video_id, status="error",
                                 error="Journal upload non configurato: upload interrotto fail-closed")
        identity = {
            "video_id": video_id, "filename": upload_filename, "size": file_size,
            "title": title, "recorded_at": recorded_at.isoformat() if recorded_at else None,
            "game_name": game_name,
        }
        try:
            prior = self._journal_prepare(identity)
        except (OSError, ValueError, json.JSONDecodeError) as e:
            return UploadOutcome(ok=False, video_id=video_id, status="error",
                                 error=f"Journal upload non leggibile/scrivibile: {e}")

        # A prior pending/accepted record is never uploaded blindly. A 200 from
        # Fireshare's details endpoint confirms indexing; 404 remains ambiguous
        # while scan-video may still be running, so recovery stays pending.
        upload_accepted = False
        already_present = False
        if prior is not None:
            try:
                remote = self.session.get(f"{self.base_url}/api/video/details/{video_id}", timeout=10)
            except requests.RequestException as e:
                return UploadOutcome(ok=False, video_id=video_id, status="partial",
                                     error=f"Recovery pending: stato remoto non raggiungibile ({e})",
                                     failure_stage="recovery_readback")
            if remote.status_code != 200 or not self._details_match(remote, video_id):
                return UploadOutcome(ok=False, video_id=video_id, status="partial",
                                     error=f"Recovery pending: asset non dimostrato indicizzato/identico (HTTP {remote.status_code}); nessun retry inviato",
                                     failure_stage="recovery_readback")
            upload_accepted = already_present = True

        # Fireshare uses checkSum only as the chunk-file transaction key. It is
        # not the content ID; a random key prevents concurrent prefix collisions.
        checksum = uuid.uuid4().hex
        logger.info("  Upload Fireshare: %s (%d chunk, %.1f MB, id: %s)",
                    upload_filename, total_chunks, file_size / 1024 / 1024, video_id)

        prior_chunk_accepted = False
        try:
            if prior is None:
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
                            # Ultimo chunk completato — Fireshare ha assemblato il file
                            logger.info("  Upload completato/accettato da Fireshare")
                            upload_accepted = True
                            break
                        elif r.status_code == 202:
                            # Chunk ricevuto; un errore successivo lascia l'esito complessivo incerto.
                            prior_chunk_accepted = True
                            continue
                        elif r.status_code == 409:
                            # Fireshare 1.9.0 restituisce duplicate + video_id dopo
                            # aver verificato il digest nel catalogo. Accettiamo il
                            # recupero solo se l'identità coincide col file inviato.
                            try:
                                duplicate = r.json()
                            except (ValueError, requests.RequestException):
                                duplicate = None
                            if not (
                                isinstance(duplicate, dict)
                                and duplicate.get("error") == "duplicate"
                                and duplicate.get("video_id") == video_id
                            ):
                                return UploadOutcome(
                                    ok=False,
                                    video_id=video_id,
                                    status="error",
                                    http_status=409,
                                    error="HTTP 409 senza conferma di duplicato: video_id mancante o non corrispondente",
                                )
                            logger.info("  Duplicato remoto verificato; recupero finalizzazione: %s", video_id)
                            already_present = True
                            break
                        else:
                            logger.error("  Chunk %d/%d fallito: HTTP %s",
                                         chunk_part, total_chunks, r.status_code)
                            return UploadOutcome(
                                ok=False,
                                video_id=video_id,
                                status="partial" if prior_chunk_accepted else "error",
                                http_status=r.status_code,
                                error=f"Chunk upload fallito con HTTP {r.status_code}" + (
                                    "; stato chunk precedente da verificare" if prior_chunk_accepted else ""
                                ),
                                failure_stage="chunk_upload" if prior_chunk_accepted else None,
                            )
        except requests.RequestException as e:
            logger.error("  Esito upload incerto per errore di rete: %s", e)
            return UploadOutcome(
                ok=False,
                video_id=video_id,
                status="partial",
                error=f"Upload non confermato dopo errore di rete; verificare prima di ritentare: {e}",
                failure_stage="chunk_upload",
            )

        if not upload_accepted and not already_present:
            return UploadOutcome(
                ok=False,
                video_id=video_id,
                status="partial",
                error="Completamento upload non confermato (manca HTTP 201); verificare prima di ritentare",
                failure_stage="upload_acceptance",
            )

        try:
            # A finalized matching record is a reprocess/recovery, not a new
            # upload attempt. Keep the monotonic state while re-verifying the
            # remote asset and any requested metadata/game association.
            if prior is None or prior.get("state") != "finalized":
                self._journal_set_state(video_id, "accepted")
        except (OSError, ValueError, json.JSONDecodeError) as e:
            return UploadOutcome(ok=False, video_id=video_id, status="partial", accepted=True,
                                 error=f"Upload accettato ma journal non aggiornabile: {e}",
                                 failure_stage="journal_acceptance")

        # 1. Verifica che il video sia stato indicizzato (scan-video in background)
        indexed = self._wait_for_indexing(video_id)
        if not indexed:
            msg = f"Video {video_id} accettato da Fireshare ma non ancora indicizzato dopo timeout"
            logger.warning("  ⚠ %s", msg)
            return UploadOutcome(
                ok=False,
                video_id=video_id,
                status="partial",
                accepted=upload_accepted,
                indexed=False,
                error=msg,
                already_present=already_present,
                failure_stage="indexing",
            )

        # 2. Aggiorna titolo e data (con retry)
        metadata_needed = bool(title or recorded_at)
        metadata_ok = True
        if metadata_needed:
            metadata_ok = self._update_metadata_with_retry(video_id, title=title, recorded_at=recorded_at)
            if not metadata_ok:
                msg = f"Video {video_id} indicizzato ma aggiornamento metadati fallito"
                logger.error("  %s", msg)
                return UploadOutcome(
                    ok=False,
                    video_id=video_id,
                    status="partial",
                    accepted=upload_accepted,
                    indexed=True,
                    metadata_updated=False,
                    error=msg,
                    already_present=already_present,
                    failure_stage="metadata_update",
                )

        # 3. Collega il gioco via SteamGridDB
        game_needed = bool(game_name)
        game_ok = True
        if game_needed:
            game_ok = self._link_game(video_id, game_name)
            if not game_ok:
                msg = f"Video {video_id} indicizzato ma collegamento gioco '{game_name}' fallito"
                logger.error("  %s", msg)
                return UploadOutcome(
                    ok=False,
                    video_id=video_id,
                    status="partial",
                    accepted=upload_accepted,
                    indexed=True,
                    metadata_updated=metadata_needed,
                    game_linked=False,
                    error=msg,
                    already_present=already_present,
                    failure_stage="game_link",
                )

        try:
            self._journal_set_state(video_id, "finalized")
        except (OSError, ValueError, json.JSONDecodeError) as e:
            return UploadOutcome(ok=False, video_id=video_id, status="partial", accepted=True,
                                 indexed=True, error=f"Finalizzazione remota non registrata nel journal: {e}",
                                 failure_stage="journal_finalization")

        return UploadOutcome(
            ok=True,
            video_id=video_id,
            status="ok",
            accepted=upload_accepted,
            indexed=True,
            metadata_updated=metadata_needed,
            game_linked=game_needed,
            already_present=already_present,
        )

    def _wait_for_indexing(self, video_id: str, max_retries: int = _META_RETRIES, delay: float = _META_RETRY_DELAY) -> bool:
        """Interroga Fireshare per verificare che il video sia presente e indicizzato."""
        for attempt in range(1, max_retries + 1):
            time.sleep(delay)
            try:
                r = self.session.get(f"{self.base_url}/api/video/details/{video_id}", timeout=10)
                # Questo endpoint è la verifica dell'asset/VideoInfo indicizzato;
                # gli altri 2xx non sono definiti come conferma nel contratto 1.9.0.
                if r.status_code == 200 and self._details_match(r, video_id):
                    logger.debug("  Video %s indicizzato (tentativo %d)", video_id, attempt)
                    return True
                elif r.status_code == 404:
                    logger.debug("  Video %s in scansione background (tentativo %d/%d)...", video_id, attempt, max_retries)
                else:
                    logger.debug("  Verifica video details %s: HTTP %s", video_id, r.status_code)
            except requests.RequestException as e:
                logger.debug("  Errore verifica video %s (tentativo %d): %s", video_id, attempt, e)
        return False

    @staticmethod
    def _details_match(response, video_id: str) -> bool:
        try:
            body = response.json()
        except (ValueError, requests.RequestException):
            return False
        return isinstance(body, dict) and body.get("video_id") == video_id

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
                self.last_list_success = False
                return set(), set()
            data = r.json()
            if isinstance(data, dict):
                # Accetta solo wrapper noti già gestiti dal client; un {} o
                # una risposta con schema inatteso non prova che il catalogo sia vuoto.
                for key in ("videos", "items", "data"):
                    if key in data:
                        data = data[key]
                        break
                else:
                    raise ValueError("risposta /api/videos senza lista riconosciuta")
            if not isinstance(data, list):
                raise ValueError("risposta /api/videos non è una lista")
            if not data:
                self.last_list_success = True
                return set(), set()
            if all(isinstance(item, str) and item for item in data):
                self.last_list_success = True
                return set(data), set()
            video_ids = set()
            path_stems = set()
            for v in data:
                if not isinstance(v, dict):
                    raise ValueError("risposta /api/videos contiene un record non-oggetto")
                # Fireshare video objects use video_id; tolerate id only for
                # verified older payloads, and reject conflicting aliases.
                vid = v.get("video_id") or v.get("id")
                if not isinstance(vid, str) or not vid:
                    raise ValueError("risposta /api/videos contiene record senza video_id/id valido")
                if v.get("video_id") and v.get("id") and v["video_id"] != v["id"]:
                    raise ValueError("risposta /api/videos contiene alias ID in conflitto")
                video_ids.add(vid)
                path = v.get("path")
                if path:
                    stem = Path(path).stem
                    path_stems.add(_normalize_stem(stem))

            self.last_list_success = True
            logger.info("Fireshare: %d video trovati nel catalogo", len(video_ids))
            return video_ids, path_stems

        except (requests.RequestException, ValueError) as e:
            logger.warning("Fireshare /api/videos non raggiungibile o non valida: %s", e)
            self.last_list_success = False
            return set(), set()

    # ---------------------------------------------------------------------------
    # Metadati (titolo, data)
    # ---------------------------------------------------------------------------

    def _update_metadata_with_retry(
        self,
        video_id: str,
        title: str | None = None,
        recorded_at: datetime | None = None,
    ) -> bool:
        """Riprova l'aggiornamento mentre scan-video completa in background.
        Ritorna True se aggiornato con successo o nessun dato richiesto, False altrimenti.
        """
        data: dict = {}
        if title:
            data["title"] = title
        if recorded_at:
            data["recorded_at"] = recorded_at.isoformat()
        if not data:
            return True

        for attempt in range(1, _META_RETRIES + 1):
            time.sleep(_META_RETRY_DELAY)
            try:
                r = self.session.put(
                    f"{self.base_url}/api/video/details/{video_id}",
                    json=data,
                    timeout=10,
                )
                if r.ok:
                    try:
                        check = self.session.get(f"{self.base_url}/api/video/details/{video_id}", timeout=10)
                        if check.status_code == 200:
                            body = check.json()
                            info = body.get("info") if isinstance(body, dict) else None
                            id_ok = body.get("video_id") == video_id
                            title_ok = title is None or (isinstance(info, dict) and info.get("title") == title)
                            stored_date = body.get("recorded_at") if isinstance(body, dict) else None
                            # Fireshare v1.9.0 parses offsets then stores dt.replace(tzinfo=None);
                            # its GET therefore returns the same wall-clock fields without an offset.
                            expected_date = recorded_at.replace(tzinfo=None).isoformat() if recorded_at else None
                            date_ok = recorded_at is None or stored_date == expected_date
                            if id_ok and title_ok and date_ok:
                                logger.debug("  Metadati verificati (tentativo %d)", attempt)
                                return True
                    except (requests.RequestException, ValueError, TypeError):
                        pass
                    logger.debug("  Read-back metadati non coerente (tentativo %d/%d)", attempt, _META_RETRIES)
                elif r.status_code == 404:
                    logger.debug("  Video non ancora in DB (tentativo %d/%d)...",
                                 attempt, _META_RETRIES)
                else:
                    logger.debug("  Metadati: HTTP %s (tentativo %d)", r.status_code, attempt)
                    return False
            except requests.RequestException as e:
                logger.debug("  Errore metadati tentativo %d: %s", attempt, e)

        logger.debug("  Metadati non aggiornati dopo %d tentativi", _META_RETRIES)
        return False

    # ---------------------------------------------------------------------------
    # Game linking
    # ---------------------------------------------------------------------------

    def _link_game(self, video_id: str, game_name: str) -> bool:
        """
        Cerca il gioco su SteamGridDB (via Fireshare), crea/trova il GameMetadata,
        poi collega il video al gioco. Ritorna True se collegato, False se errore.
        """
        steamgriddb_id, canonical_name = self._search_steamgrid(game_name)
        if not steamgriddb_id:
            logger.debug("  Gioco '%s' non trovato su SteamGridDB", game_name)
            return False

        game_id = self._ensure_game(canonical_name, steamgriddb_id)
        if not game_id:
            return False

        try:
            r = self.session.post(
                f"{self.base_url}/api/videos/{video_id}/game",
                json={"game_id": game_id},
                timeout=10,
            )
            if r.ok:
                check = self.session.get(f"{self.base_url}/api/videos/{video_id}/game", timeout=10)
                if check.status_code == 200:
                    body = check.json()
                    if isinstance(body, dict) and body.get("id") == game_id:
                        logger.info("  Gioco collegato e verificato: %s", canonical_name)
                        return True
                logger.debug("  Read-back collegamento gioco non coerente")
                return False
            else:
                logger.debug("  Game link fallito: HTTP %s", r.status_code)
                return False
        except (requests.RequestException, ValueError, TypeError) as e:
            logger.debug("  Errore game link/read-back: %s", e)
            return False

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
            items = r.json()
            if not items or not isinstance(items, list):
                return None, None
            first = items[0]
            return first.get("id"), first.get("name")
        except requests.RequestException as e:
            logger.debug("  Errore SteamGridDB search: %s", e)
            return None, None

    def _ensure_game(self, name: str, steamgriddb_id: int) -> int | None:
        """
        Crea il gioco nel DB di Fireshare o ritorna l'id se esiste già.
        POST /api/games è idempotente: se esiste già ritorna il record esistente.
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

    def _journal_prepare(self, identity: dict) -> dict | None:
        path = self.upload_journal_path
        if path is None:
            raise ValueError("upload journal path missing")
        lock = path.with_name(path.name + ".lock")
        with _file_lock(lock):
            try:
                if path.is_symlink() or (path.exists() and not path.is_file()):
                    raise ValueError("upload journal must be a regular file")
                data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            except json.JSONDecodeError as e:
                raise ValueError("upload journal JSON is corrupt") from e
            if not isinstance(data, dict):
                raise ValueError("upload journal root must be an object")
            prior = data.get(identity["video_id"])
            if prior is not None:
                if not isinstance(prior, dict) or any(prior.get(k) != v for k, v in identity.items()):
                    raise ValueError("upload identity differs from existing journal entry")
                return prior
            data[identity["video_id"]] = {**identity, "state": "pending"}
            _atomic_json_write(path, data)
            return None

    def _journal_set_state(self, video_id: str, state: str) -> None:
        path = self.upload_journal_path
        if path is None:
            raise ValueError("upload journal path missing")
        if state not in {"pending", "accepted", "finalized"}:
            raise ValueError("invalid journal state")
        with _file_lock(path.with_name(path.name + ".lock")):
            if path.is_symlink() or not path.is_file():
                raise ValueError("upload journal missing or not a regular file")
            data = json.loads(path.read_text(encoding="utf-8"))
            entry = data.get(video_id) if isinstance(data, dict) else None
            if not isinstance(entry, dict):
                raise ValueError("upload journal intent missing")
            order = {"pending": 0, "accepted": 1, "finalized": 2}
            if entry.get("state") not in order or order[state] < order[entry["state"]]:
                raise ValueError("invalid upload journal state transition")
            entry["state"] = state
            _atomic_json_write(path, data)

    @staticmethod
    def _compute_video_id(path: Path) -> str | None:
        """
        Calcola il video_id come Fireshare 1.9.0: xxhash xxh3_128 sui primi 16MB.
        Ritorna digest hex a 32 caratteri, oppure None in caso di errore o dipendenza assente.
        """
        try:
            import xxhash
            if not hasattr(xxhash, "xxh3_128_hexdigest") and not hasattr(xxhash, "xxh3_128"):
                return None
            with open(path, "rb") as f:
                first_16mb = f.read(16 * 1024 * 1024)
            if hasattr(xxhash, "xxh3_128_hexdigest"):
                return xxhash.xxh3_128_hexdigest(first_16mb)
            else:
                h = xxhash.xxh3_128()
                h.update(first_16mb)
                return h.hexdigest()
        except Exception:
            return None


def from_config(config: dict, upload_journal_path: Path | None = None) -> "FireshareClient | None":
    """Crea un FireshareClient dalla config, ritorna None se non configurato."""
    fs = config.get("fireshare", {})
    url = fs.get("url", "")
    username = fs.get("username", "")
    password = fs.get("password", "")
    if not url or not username or not password:
        return None
    try:
        return FireshareClient(url, username, password, upload_journal_path=upload_journal_path)
    except Exception as e:
        logger.warning("Impossibile connettersi a Fireshare: %s", e)
        return None
