"""
Deduplicazione clip — check a due livelli:

  Layer 1 (veloce): processed.json — log locale di Clipper, controllo istantaneo.
  Layer 2 (universale): scansione NFO nella libreria — rileva clip già presenti
      indipendentemente dalla fonte (Clipper, upload manuale, altra macchina, ecc.).
      Legge il tag <original_filename> da ogni .nfo trovato nella libreria.
      La scansione avviene una sola volta per sessione (in-memory set).

  Layer 3 (opzionale): Jellyfin API — se configurata, interroga direttamente
      il server per ottenere la lista degli item già indicizzati.
"""

import json
import logging
import os
import stat
import tempfile
from contextlib import contextmanager
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import requests
from .fireshare_client import _normalize_stem


class ProcessedLogError(Exception):
    """Sollevata quando il registro processed.json e corrotto, non leggibile o ha schema invalido."""
    pass

_MIN_TITLE_LEN = 6  # lunghezza minima del suffisso-titolo per evitare falsi positivi


def _stem_matches(local: str, fireshare_stems: set[str]) -> bool:
    """Match fuzzy tra stem locale e stem Fireshare.

    Controlla in ordine:
    1. Match esatto.
    2. Stessa data + substring (es. Fireshare aggiunge 'Olympics' al nome).
    3. Stessa data + suffisso-titolo comune ≥ _MIN_TITLE_LEN caratteri
       (gestisce nome gioco diverso: 'FC25' vs 'eFootball').
    """
    if local in fireshare_stems:
        return True

    date = local[:8]
    local_tail = local[8:]  # parte dopo YYYYMMDD

    for fs in fireshare_stems:
        if not fs.startswith(date):
            continue
        # Substring: uno contiene l'altro (parola extra nel titolo Fireshare)
        if local in fs or fs in local:
            return True
        # Suffisso-titolo comune (gioco rilevato diversamente)
        fs_tail = fs[8:]
        common = 0
        for i in range(1, min(len(local_tail), len(fs_tail)) + 1):
            if local_tail[-i] == fs_tail[-i]:
                common = i
            else:
                break
        if common >= _MIN_TITLE_LEN:
            return True

    return False


logger = logging.getLogger(__name__)

_LOG_FILENAME = "processed.json"


# ---------------------------------------------------------------------------
# Layer 1 — log locale JSON
# ---------------------------------------------------------------------------

def _log_path(project_root: Path | None = None, config: dict | None = None, explicit_path: Path | None = None) -> Path:
    """Risolve il percorso del file processed.json in modo deterministico e non distruttivo.

    Ordine di risoluzione:
    1. explicit_path se fornito da CLI o chiamante
    2. config['paths']['processed_log'] se configurato
    3. File processed.json esistente in project_root
    4. File processed.json esistente nel genitore di project_root (es. root monorepo se project_root e cli/)
    5. Se project_root e specificato ma il file non esiste ancora: project_root / 'processed.json'
    6. Se project_root e None: file processed.json esistente in cwd oppure cwd / 'processed.json'
    """
    if explicit_path is not None:
        return Path(explicit_path)
    if config and isinstance(config, dict):
        cfg_paths = config.get("paths", {})
        if isinstance(cfg_paths, dict) and cfg_paths.get("processed_log"):
            p = Path(cfg_paths["processed_log"])
            if not p.is_absolute() and project_root:
                return Path(project_root) / p
            return p
    if project_root is not None:
        p_root = Path(project_root)
        if (p_root / _LOG_FILENAME).is_file():
            return p_root / _LOG_FILENAME
        if (p_root.parent / _LOG_FILENAME).is_file():
            return p_root.parent / _LOG_FILENAME
        return p_root / _LOG_FILENAME
    cwd_candidate = Path.cwd() / _LOG_FILENAME
    if cwd_candidate.is_file():
        return cwd_candidate
    return cwd_candidate


def _validate_log_data(data, log_path: Path) -> dict:
    """Valida lo schema minimo usato dai consumer del registro."""
    if not isinstance(data, dict):
        raise ProcessedLogError(
            f"Schema del registro duplicati non valido in {log_path}: atteso mapping JSON di oggetti"
        )
    for key, entry in data.items():
        if not isinstance(entry, dict):
            raise ProcessedLogError(
                f"Schema del registro duplicati non valido in {log_path}: "
                f"entry '{key}' non e un oggetto JSON"
            )
        if "destination" in entry and not isinstance(entry["destination"], str):
            raise ProcessedLogError(
                f"Schema del registro duplicati non valido in {log_path}: "
                f"destination dell'entry '{key}' deve essere una stringa"
            )
    return data


def _load_log_snapshot(log_path: Path) -> tuple[dict, bytes | None]:
    """Legge registro e preimage byte esatta, senza modificare il file.

    Un file assente e il contratto legacy di un registro nuovo. Symlink, path non
    regolari, permessi insufficienti, UTF-8 invalido, JSON malformato e schema
    incoerente falliscono esplicitamente prima di qualunque scrittura.
    """
    try:
        st = log_path.lstat()
    except FileNotFoundError:
        return {}, None
    except OSError as e:
        raise ProcessedLogError(f"Impossibile accedere al registro duplicati ({log_path}): {e}") from e

    if stat.S_ISLNK(st.st_mode):
        raise ProcessedLogError(
            f"Il registro duplicati non puo essere un symlink: {log_path}"
        )
    if not stat.S_ISREG(st.st_mode):
        raise ProcessedLogError(
            f"Il percorso del registro duplicati non e un file regolare: {log_path}"
        )

    try:
        raw = log_path.read_bytes()
    except OSError as e:
        logger.error("Errore di I/O durante la lettura del registro duplicati %s: %s", log_path, e)
        raise ProcessedLogError(f"Impossibile leggere il registro duplicati ({log_path}): {e}") from e

    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        logger.error("Registro duplicati non UTF-8 in %s: %s", log_path, e)
        raise ProcessedLogError(
            f"Registro duplicati non valido in {log_path}: contenuto UTF-8 non valido"
        ) from e

    try:
        data = json.loads(decoded)
    except json.JSONDecodeError as e:
        logger.error("Registro duplicati corrotto o JSON non valido in %s: %s", log_path, e)
        raise ProcessedLogError(f"Registro duplicati corrotto o JSON non valido in {log_path}: {e}") from e

    return _validate_log_data(data, log_path), raw


def _load_log(log_path: Path) -> dict:
    """Carica e valida il registro duplicati; un file assente equivale a un registro nuovo."""
    data, _ = _load_log_snapshot(log_path)
    return data


@contextmanager
def _processed_lock(path: Path):
    """Serialize processed.json updates across Clipper processes."""
    lock_path = path.with_name(path.name + ".lock")
    with lock_path.open("a+b") as lock_file:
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


def _atomic_write_bytes(target: Path, content: bytes) -> None:
    """Sostituisce atomicamente un file con contenuto byte, preservando il mode esistente.

    Garanzia limitata a flush/fsync del file temporaneo e os.replace nello stesso
    filesystem. Non promette durabilita contro power loss, sincronizzazione della
    directory o preservazione di xattr/ACL.
    """
    temp_file: Path | None = None
    existing_mode: int | None = None
    try:
        try:
            st = target.lstat()
            if stat.S_ISREG(st.st_mode):
                existing_mode = stat.S_IMODE(st.st_mode)
        except FileNotFoundError:
            pass

        with tempfile.NamedTemporaryFile(
            "wb",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as f:
            temp_file = Path(f.name)
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        if existing_mode is not None:
            os.chmod(temp_file, existing_mode)
        os.replace(temp_file, target)
    except Exception:
        if temp_file is not None and temp_file.exists():
            try:
                temp_file.unlink()
            except OSError:
                pass
        raise


def _save_log(log_path: Path, data: dict) -> None:
    """Merge and atomically save the log under a cross-process lock."""
    with _processed_lock(log_path):
        latest = _load_log(log_path)
        latest.update(data)
        _validate_log_data(latest, log_path)
        content = json.dumps(latest, indent=2, ensure_ascii=False).encode("utf-8")
        _atomic_write_bytes(log_path, content)


def _delete_log_entry(log_path: Path, key: str) -> None:
    with _processed_lock(log_path):
        latest = _load_log(log_path)
        latest.pop(key, None)
        _validate_log_data(latest, log_path)
        _atomic_write_bytes(log_path, json.dumps(latest, indent=2, ensure_ascii=False).encode("utf-8"))


def _entry_key(video_path: Path, size: int | None = None) -> str:
    """Chiave: nome file + dimensione in byte."""
    if size is None:
        size = video_path.stat().st_size
    return f"{video_path.name}::{size}"


def _check_local_log(video_path: Path, project_root: Path, config: dict | None = None, explicit_log_path: Path | None = None) -> str | None:
    """
    Ritorna la destination se trovata nel log locale E il file esiste ancora sul server.
    Se il file di destinazione è stato cancellato, rimuove la entry dal log e ritorna None.
    """
    log_path = _log_path(project_root, config=config, explicit_path=explicit_log_path)
    log = _load_log(log_path)
    key = _entry_key(video_path)
    entry = log.get(key)
    if not entry:
        return None

    destination = entry.get("destination", "")
    if not destination:
        return None

    dest_path = Path(destination)
    # Se la destinazione è relativa (es. "fireshare/...") o non esiste localmente,
    # ci fidiamo del log senza controllare il filesystem (upload remoto).
    if dest_path.is_absolute():
        if not dest_path.exists():
            # Percorso assoluto locale non più presente: rimuovi e riprocessa
            logger.info("Destinazione non trovata, rimuovo dal log: %s", destination)
            _delete_log_entry(log_path, key)
            return None
        return destination

    # Percorso relativo = destinazione remota (Fireshare): ci fidiamo del log
    return destination


def mark_as_processed(
    video_path: Path,
    destination: Path,
    project_root: Path,
    size: int | None = None,
    fireshare_video_id: str | None = None,
    config: dict | None = None,
    explicit_log_path: Path | None = None,
) -> None:
    """Registra la clip come processata con successo nel log locale.
    Accetta size pre-catturata per evitare stat() su file già spostato.
    Accetta config ed explicit_log_path per determinare il percorso del registro."""
    log_path = _log_path(project_root, config=config, explicit_path=explicit_log_path)
    log = _load_log(log_path)
    entry = {
        "filename": video_path.name,
        "size": size,
        "processed_at": datetime.now().isoformat(timespec="seconds"),
        "destination": str(destination),
    }
    if fireshare_video_id:
        entry["fireshare_video_id"] = fireshare_video_id
    log[_entry_key(video_path, size)] = entry
    _save_log(log_path, log)
    logger.debug("Registrata come processata in %s: %s", log_path, video_path.name)


# ---------------------------------------------------------------------------
# Layer 2 — scansione NFO nella libreria
# ---------------------------------------------------------------------------

def _scan_library_nfos(library_path: Path) -> set[str]:
    """
    Scansiona ricorsivamente tutti gli .nfo nella libreria ed estrae
    il valore del tag <original_filename>.
    Ritorna un set di nomi file originali già presenti.
    """
    known = set()
    if not library_path.exists():
        return known
    for nfo_file in library_path.rglob("*.nfo"):
        try:
            tree = ET.parse(nfo_file)
            el = tree.find("original_filename")
            if el is not None and el.text:
                known.add(el.text.strip())
        except ET.ParseError as e:
            logger.debug("NFO non parsabile %s: %s", nfo_file.name, e)
        except OSError:
            pass
    return known


# ---------------------------------------------------------------------------
# Layer 3 — Jellyfin API (opzionale)
# ---------------------------------------------------------------------------

def _scan_jellyfin(jellyfin_config: dict) -> set[str]:
    """
    Interroga l'API Jellyfin per recuperare i nomi originali degli item.
    Richiede jellyfin.url e jellyfin.api_key in config.yaml.
    Ritorna set di nomi file (OriginalTitle o Name).
    """
    url = jellyfin_config.get("url", "").rstrip("/")
    api_key = jellyfin_config.get("api_key", "")
    if not url or not api_key:
        return set()

    try:
        resp = requests.get(
            f"{url}/Items",
            params={
                "recursive": "true",
                "includeItemTypes": "Movie",
                "fields": "OriginalTitle,ProviderIds",
                "limit": 5000,
            },
            headers={"X-Emby-Token": api_key},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        known = set()
        for item in data.get("Items", []):
            # Jellyfin salva l'OriginalTitle dal tag <original_filename> nell'NFO
            orig = item.get("OriginalTitle") or item.get("Name") or ""
            if orig:
                known.add(orig.strip())
        logger.info("Jellyfin API: %d item trovati", len(known))
        return known
    except requests.RequestException as e:
        logger.warning("Jellyfin API non raggiungibile: %s", e)
        return set()


# ---------------------------------------------------------------------------
# Interfaccia pubblica
# ---------------------------------------------------------------------------

class DedupChecker:
    """
    Controlla i duplicati in modo efficiente per un'intera sessione.
    La scansione NFO e l'API Jellyfin vengono chiamate una sola volta
    all'inizializzazione, poi tutto avviene in-memory.
    """

    def __init__(self, library_path: Path, project_root: Path, config: dict, fireshare_client=None, explicit_log_path: Path | None = None):
        self._project_root = project_root
        self._library_path = library_path
        self._config = config
        self._explicit_log_path = explicit_log_path
        self._fireshare = fireshare_client

        # Verifica preventiva dello stato locale del log duplicati
        log_p = _log_path(self._project_root, config=self._config, explicit_path=self._explicit_log_path)
        _load_log(log_p)

        logger.info("Costruzione indice duplicati...")

        # Layer 2: NFO nella libreria
        self._library_known: set[str] = _scan_library_nfos(library_path)
        logger.info(
            "  NFO library: %d clip già presenti", len(self._library_known)
        )

        # Layer 3: Jellyfin API (solo se configurata)
        jellyfin_cfg = config.get("jellyfin", {})
        self._jellyfin_known: set[str] = (
            _scan_jellyfin(jellyfin_cfg) if jellyfin_cfg.get("url") else set()
        )
        if self._jellyfin_known:
            logger.info(
                "  Jellyfin API: %d item indicizzati", len(self._jellyfin_known)
            )

        # Layer 4: Fireshare API (se client disponibile)
        self._fireshare_connected = fireshare_client is not None
        self._fireshare_video_ids: set[str] = set()
        self._fireshare_path_stems: set[str] = set()
        if self._fireshare_connected:
            self._fireshare_video_ids, self._fireshare_path_stems = fireshare_client.list_video_info()
            logger.info("  Fireshare: %d video presenti", len(self._fireshare_video_ids))

    def is_duplicate(self, video_path: Path) -> tuple[bool, str]:
        """
        Ritorna (True, motivo) se la clip è già presente, (False, "") altrimenti.
        Controlla in ordine: log locale → NFO library → Jellyfin API.
        """
        # Layer 1: log locale + verifica Fireshare se abbiamo il video_id
        dest = _check_local_log(video_path, self._project_root, config=self._config, explicit_log_path=self._explicit_log_path)
        if dest:
            if self._fireshare_connected and dest.startswith("fireshare"):
                log_p = _log_path(self._project_root, config=self._config, explicit_path=self._explicit_log_path)
                log = _load_log(log_p)
                key = _entry_key(video_path)
                entry = log.get(key, {})
                video_id = entry.get("fireshare_video_id")

                # Protezione P0 / Fireshare 1.9.0:
                # 1. NON cancellare mai se l'elenco remoto non è autoritativo (es. rete giù, 401, 500, timeout).
                # 2. NON cancellare mai ID legacy a 16 hex: non confrontabili con gli ID a 32 hex di Fireshare 1.9.0.
                # 3. Solo se l'ID è un digest a 32 hex di Fireshare 1.9.0, la chiamata remota ha avuto successo pieno
                #    ed è garantita completa e il video_id non è presente nel catalogo remoto, è autoritativo 'not found'.
                is_authoritative = getattr(self._fireshare, "last_list_success", False)
                is_v190_id = bool(
                    isinstance(video_id, str)
                    and len(video_id) == 32
                    and all(char in "0123456789abcdefABCDEF" for char in video_id)
                )

                # /api/videos ha forma verificabile, ma non è stata dimostrata
                # la completezza/paginazione del catalogo: l'assenza in uno
                # snapshot non autorizza a cancellare una registrazione locale.
                if video_id and is_authoritative and is_v190_id and (video_id not in self._fireshare_video_ids):
                    logger.warning(
                        "ID assente dallo snapshot Fireshare (completezza non verificata); "
                        "mantengo il registro locale: %s", video_path.name,
                    )
            return True, f"log locale → {dest}"

        # Layer 2: NFO nella libreria
        if video_path.name in self._library_known:
            return True, "trovata in NFO libreria"

        # Layer 3: Jellyfin API
        if video_path.name in self._jellyfin_known:
            return True, "trovata in Jellyfin"

        # Layer 4a: match per nome file normalizzato contro i path di Fireshare.
        # Funziona per tutti i formati (MOV, MP4) indipendentemente dal remux.
        if self._fireshare_path_stems:
            local_stem = _normalize_stem(video_path.stem)
            if _stem_matches(local_stem, self._fireshare_path_stems):
                return True, "già presente su Fireshare (nome file)"

        # Layer 4b: confronto diretto con Fireshare via xxhash (solo MP4 — i MOV vengono
        # remuxati prima dell'upload quindi l'hash del file originale non corrisponderebbe)
        if self._fireshare_connected and self._fireshare_video_ids and self._fireshare:
            if video_path.suffix.lower() != ".mov":
                compute_fn = getattr(self._fireshare, "_compute_video_id", None)
                if compute_fn:
                    vid = compute_fn(video_path)
                    if vid and vid in self._fireshare_video_ids:
                        return True, "già presente su Fireshare (xxhash)"

        return False, ""

    def mark_processed(self, video_path: Path, destination: Path, size: int | None = None, fireshare_video_id: str | None = None) -> None:
        """Aggiorna log locale e indice in-memory dopo un processing riuscito.
        Passa size pre-catturata se il file è già stato spostato."""
        mark_as_processed(video_path, destination, self._project_root, size=size, fireshare_video_id=fireshare_video_id, config=self._config, explicit_log_path=self._explicit_log_path)
        self._library_known.add(video_path.name)
        if destination.parts and destination.parts[0] == "fireshare":
            if fireshare_video_id:
                self._fireshare_video_ids.add(fireshare_video_id)
            self._fireshare_path_stems.add(_normalize_stem(destination.stem))


def list_processed(project_root: Path, config: dict | None = None, explicit_log_path: Path | None = None) -> list[dict]:
    """Ritorna lista di tutte le clip nel log locale (per --list-processed)."""
    log_p = _log_path(project_root, config=config, explicit_path=explicit_log_path)
    log = _load_log(log_p)
    return list(log.values())
