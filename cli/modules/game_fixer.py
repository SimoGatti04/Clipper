"""
Correzione e merge nome gioco nella libreria Jellyfin.

Funzionalità:
  - Rinomina o accorpa cartelle gioco
  - Wildcard nei nomi sbagliati (es. "ea fc *")
  - Spec file per operazioni batch
  - Transazioni con rollback: ogni fix può essere confermato o annullato
"""

import fnmatch
import json
import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from .dedup import (
    ProcessedLogError,
    _atomic_write_bytes,
    _load_log_snapshot,
    _log_path,
)

logger = logging.getLogger(__name__)

_EPISODE_RE = re.compile(r"S(\d+)E(\d+)", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Transaction — esegui operazioni con possibilità di rollback
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TransactionFailure:
    operation: str
    path: str
    error: str


@dataclass(frozen=True)
class TransactionResult:
    complete: bool
    failures: tuple[TransactionFailure, ...] = field(default_factory=tuple)

    def error_summary(self) -> str:
        if not self.failures:
            return "nessun errore"
        return "; ".join(
            f"{failure.operation} {failure.path}: {failure.error}"
            for failure in self.failures
        )


class FixOperationError(Exception):
    """Errore di preparazione di un fix, con esito del rollback automatico."""

    def __init__(self, message: str, primary: BaseException, rollback_result: TransactionResult):
        super().__init__(message)
        self.primary = primary
        self.rollback_result = rollback_result


class FixRollbackIncomplete(FixOperationError):
    """Il rollback non ha ripristinato integralmente lo stato: serve recupero manuale."""


@dataclass
class _MoveOp:
    src: Path
    dst: Path
    label: str


@dataclass
class _WriteOp:
    path: Path
    original: bytes
    label: str


@dataclass
class _RenameDirOp:
    old: Path
    new: Path
    label: str


class Transaction:
    """Registra compensazioni prima delle mutazioni e verifica il rollback."""

    def __init__(self):
        self._ops: list[_MoveOp | _WriteOp | _RenameDirOp] = []
        self._pending_deletes: list[Path] = []
        self._created_dirs: list[Path] = []
        self._rollback_result: TransactionResult | None = None
        self._commit_result: TransactionResult | None = None

    @staticmethod
    def _lexists(path: Path) -> bool:
        return os.path.lexists(path)

    def _ensure_parent(self, parent: Path) -> None:
        missing: list[Path] = []
        current = parent
        while not self._lexists(current):
            missing.append(current)
            if current.parent == current:
                break
            current = current.parent
        for directory in reversed(missing):
            try:
                directory.mkdir()
            except FileExistsError:
                continue
            self._created_dirs.append(directory)

    def move_file(self, src: Path, dst: Path, label: str | None = None) -> None:
        # Un move su destinazione esistente puo sovrascrivere dati non registrati
        # nella transazione. Fallire prima della mutazione mantiene il rollback
        # ricostruibile anche con file omonimi.
        if not self._lexists(src):
            raise FileNotFoundError(f"Sorgente del move assente: {src}")
        if self._lexists(dst):
            raise FileExistsError(f"Destinazione del move gia esistente: {dst}")
        self._ensure_parent(dst.parent)
        op = _MoveOp(src=src, dst=dst, label=label or src.name)
        self._ops.append(op)
        shutil.move(str(src), dst)

    def write_file(self, path: Path, new_content: str, label: str | None = None) -> None:
        original = path.read_bytes()
        self.write_bytes(path, new_content.encode("utf-8"), original, label=label)

    def write_bytes(self, path: Path, new_content: bytes, original: bytes,
                    label: str | None = None) -> None:
        if new_content == original:
            return
        op = _WriteOp(path=path, original=original, label=label or path.name)
        self._ops.append(op)
        _atomic_write_bytes(path, new_content)

    def rename_dir(self, old: Path, new: Path, label: str | None = None) -> None:
        if not self._lexists(old):
            raise FileNotFoundError(f"Directory da rinominare assente: {old}")
        if self._lexists(new):
            raise FileExistsError(f"Directory di destinazione gia esistente: {new}")
        op = _RenameDirOp(old=old, new=new, label=label or old.name)
        self._ops.append(op)
        old.rename(new)

    def schedule_delete(self, path: Path) -> None:
        """La cartella viene eliminata solo al commit, non durante l'esecuzione."""
        self._pending_deletes.append(path)

    def _undo_move(self, op: _MoveOp) -> None:
        src_exists = self._lexists(op.src)
        dst_exists = self._lexists(op.dst)
        if src_exists and not dst_exists:
            return
        if dst_exists and not src_exists:
            self._ensure_parent(op.src.parent)
            shutil.move(str(op.dst), op.src)
            if not self._lexists(op.src) or self._lexists(op.dst):
                raise OSError("ripristino move non verificato")
            return
        if src_exists and dst_exists:
            raise OSError("stato ambiguo: sorgente e destinazione esistono entrambe")
        raise OSError("ne sorgente ne destinazione existono durante il rollback")

    def _undo_write(self, op: _WriteOp) -> None:
        if not self._lexists(op.path):
            raise OSError("file da ripristinare assente")
        if op.path.read_bytes() == op.original:
            return
        _atomic_write_bytes(op.path, op.original)
        if op.path.read_bytes() != op.original:
            raise OSError("ripristino byte-per-byte non verificato")

    def _undo_rename_dir(self, op: _RenameDirOp) -> None:
        old_exists = self._lexists(op.old)
        new_exists = self._lexists(op.new)
        if old_exists and not new_exists:
            return
        if new_exists and not old_exists:
            op.new.rename(op.old)
            if not self._lexists(op.old) or self._lexists(op.new):
                raise OSError("ripristino rename directory non verificato")
            return
        if old_exists and new_exists:
            raise OSError("stato ambiguo: vecchia e nuova directory esistono entrambe")
        raise OSError("ne vecchia ne nuova directory esistono durante il rollback")

    def rollback(self) -> TransactionResult:
        """Esegue tutte le compensazioni in ordine inverso e riporta i fallimenti."""
        if self._rollback_result is not None:
            return self._rollback_result

        failures: list[TransactionFailure] = []
        for op in reversed(self._ops):
            try:
                if isinstance(op, _MoveOp):
                    self._undo_move(op)
                elif isinstance(op, _WriteOp):
                    self._undo_write(op)
                elif isinstance(op, _RenameDirOp):
                    self._undo_rename_dir(op)
                else:
                    raise RuntimeError(f"operazione transazionale sconosciuta: {op!r}")
            except Exception as e:
                failures.append(TransactionFailure(
                    operation=type(op).__name__,
                    path=str(getattr(op, "path", None) or getattr(op, "dst", None) or getattr(op, "new", "")),
                    error=str(e),
                ))
                logger.error("Errore rollback %s %s: %s", type(op).__name__, op, e)

        for directory in reversed(self._created_dirs):
            try:
                directory.rmdir()
            except FileNotFoundError:
                continue
            except OSError as e:
                failures.append(TransactionFailure(
                    operation="remove_created_dir",
                    path=str(directory),
                    error=str(e),
                ))
                logger.error("Errore rimozione directory creata %s: %s", directory, e)

        result = TransactionResult(complete=not failures, failures=tuple(failures))
        self._rollback_result = result
        if not result.complete:
            logger.error("ROLLBACK_INCOMPLETE / MANUAL_RECOVERY_REQUIRED: %s", result.error_summary())
        return result

    def commit(self) -> TransactionResult:
        """Elimina i residui pianificati e riporta eventuali cleanup incompleti."""
        if self._commit_result is not None:
            return self._commit_result
        if self._rollback_result is not None:
            raise RuntimeError("Transazione gia annullata; commit non consentito")

        failures: list[TransactionFailure] = []
        for path in self._pending_deletes:
            if not self._lexists(path):
                continue
            try:
                shutil.rmtree(path)
            except Exception as e:
                failures.append(TransactionFailure(
                    operation="cleanup_delete",
                    path=str(path),
                    error=str(e),
                ))
                logger.error("Errore eliminazione cartella %s: %s", path, e)

        result = TransactionResult(complete=not failures, failures=tuple(failures))
        self._commit_result = result
        if not result.complete:
            logger.error("COMMIT_INCOMPLETE: %s", result.error_summary())
        return result


# ---------------------------------------------------------------------------
# Wildcard expansion
# ---------------------------------------------------------------------------

def expand_pattern(pattern: str, library_path: Path) -> list[str]:
    """Espande wildcard contro le cartelle nella libreria."""
    if "*" not in pattern and "?" not in pattern:
        return [pattern]
    folders = [f.name for f in library_path.iterdir() if f.is_dir()]
    matched = [f for f in folders if fnmatch.fnmatch(f.lower(), pattern.lower())]
    if not matched:
        logger.warning("Nessuna cartella corrisponde al pattern '%s'", pattern)
    return matched


# ---------------------------------------------------------------------------
# Spec file
# ---------------------------------------------------------------------------

def parse_spec_file(spec_path: Path) -> list[tuple[list[str], str]]:
    """
    Legge un file di specifica fix. Formato:
        # commento
        nome sbagliato > nome corretto
        nome1, nome2, ea fc * > nome corretto

    Ritorna lista di (wrong_names, correct_name).
    """
    ops = []
    for line in spec_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ">" not in line:
            logger.warning("Riga spec non valida (manca '>'): %s", line)
            continue
        left, _, right = line.partition(">")
        wrong_names = [n.strip() for n in left.split(",") if n.strip()]
        correct = right.strip()
        if wrong_names and correct:
            ops.append((wrong_names, correct))
    return ops


# ---------------------------------------------------------------------------
# Esecuzione fix
# ---------------------------------------------------------------------------

def fix_game_name(
    old_name: str,
    new_name: str,
    library_path: Path,
    project_root: Path,
    config: dict | None = None,
    explicit_log_path: Path | None = None,
) -> Transaction:
    """
    Esegue il fix e ritorna una Transaction gia applicata in modo provvisorio.
    Chiama txn.commit() per confermare o txn.rollback() per annullare.
    Prima della prima mutazione valida il registro e ne conserva la preimage byte.
    """
    old_folder = library_path / old_name
    new_folder = library_path / new_name

    if not old_folder.exists():
        raise FileNotFoundError(f"Cartella non trovata: {old_folder}")
    if new_folder.exists() and not new_folder.is_dir():
        raise NotADirectoryError(f"Destinazione non e una directory: {new_folder}")

    # Preflight read-only: stessa risoluzione e stessi dati usati poi dall'update.
    log_path = _log_path(project_root, config=config, explicit_path=explicit_log_path)
    log_data, log_preimage = _load_log_snapshot(log_path)
    updated_log_data = _build_updated_log_data(log_data, old_folder, new_folder)

    txn = Transaction()
    try:
        if new_folder.exists():
            logger.info("  Merge '%s' → '%s'", old_name, new_name)
            _merge_into(txn, old_folder, new_folder, old_name, new_name)
            txn.schedule_delete(old_folder)
        else:
            logger.info("  Rinomina '%s' → '%s'", old_name, new_name)
            _rename_in_place(txn, old_folder, new_folder, old_name, new_name)

        _update_processed_log(
            txn,
            log_path=log_path,
            log_preimage=log_preimage,
            updated_data=updated_log_data,
        )
    except BaseException as primary:
        rollback_result = txn.rollback()
        if not rollback_result.complete:
            raise FixRollbackIncomplete(
                "Operazione --fix fallita e rollback incompleto: "
                f"MANUAL_RECOVERY_REQUIRED ({rollback_result.error_summary()})",
                primary=primary,
                rollback_result=rollback_result,
            ) from primary
        if isinstance(primary, (KeyboardInterrupt, SystemExit)):
            raise
        raise FixOperationError(
            f"Operazione --fix fallita; rollback completato: {primary}",
            primary=primary,
            rollback_result=rollback_result,
        ) from primary

    return txn


def _build_updated_log_data(data: dict, old_folder: Path, new_folder: Path) -> dict | None:
    """Calcola l'update del registro senza eseguire scritture."""
    old_prefix = str(old_folder)
    new_prefix = str(new_folder)
    old_prefix_with_sep = old_prefix if old_prefix.endswith(os.sep) else old_prefix + os.sep
    updated_data = {}
    changed = False
    for key, entry in data.items():
        destination = entry.get("destination")
        if (
            isinstance(destination, str)
            and (destination == old_prefix or destination.startswith(old_prefix_with_sep))
        ):
            updated_data[key] = {
                **entry,
                "destination": new_prefix + destination[len(old_prefix):],
            }
            changed = True
        else:
            updated_data[key] = entry
    return updated_data if changed else None


def _rename_in_place(
    txn: Transaction,
    old_folder: Path,
    new_folder: Path,
    old_name: str,
    new_name: str,
) -> None:
    _update_tvshow_nfo(txn, old_folder / "tvshow.nfo", old_name, new_name)

    for season_dir in sorted(old_folder.glob("Season *")):
        for f in sorted(season_dir.iterdir()):
            if f.suffix == ".nfo":
                _update_episode_nfo(txn, f, old_name, new_name)
            new_filename = _fix_episode_filename(f.name, old_name, new_name)
            if new_filename != f.name:
                logger.info("    %s → %s", f.name, new_filename)
                txn.move_file(f, season_dir / new_filename)

    txn.rename_dir(old_folder, new_folder)


def _merge_into(
    txn: Transaction,
    old_folder: Path,
    new_folder: Path,
    old_name: str,
    new_name: str,
) -> None:
    for season_dir in sorted(old_folder.glob("Season *")):
        target_season = new_folder / season_dir.name
        next_ep = _next_episode_number(target_season)

        for ep_num, files in sorted(_group_by_episode(season_dir).items()):
            new_ep = next_ep
            next_ep += 1
            for f in files:
                if f.suffix == ".nfo":
                    _update_episode_nfo(txn, f, old_name, new_name, new_episode=new_ep)
                new_filename = _replace_episode_number(
                    _fix_episode_filename(f.name, old_name, new_name), new_ep
                )
                dest = target_season / new_filename
                logger.info("    %s → %s/%s", f.name, target_season.name, new_filename)
                txn.move_file(f, dest)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _replace_prefix(filename: str, old: str, new: str) -> str:
    return (new + filename[len(old):]) if filename.startswith(old) else filename


def _fix_episode_filename(filename: str, old: str, new: str) -> str:
    """
    Sostituisce sia il prefisso (prima di SxxExx) che il titolo (dopo SxxExx)
    quando corrispondono al vecchio nome gioco o a una sua variante DLC.
    Es: "Score! World Goals S01E01 Score! World Goals.mp4"
        → "Rematch S01E01 Rematch.mp4"
    """
    # 1. Correggi prefisso
    result = _replace_prefix(filename, old, new)

    # 2. Correggi titolo: parte dopo SxxExx (prima dell'estensione e di eventuali date)
    m = _EPISODE_RE.search(result)
    if not m:
        return result

    after_ep = result[m.end():].lstrip()  # es. "Score! World Goals 2025-06-25.mp4"
    stem_after, _, ext = after_ep.rpartition(".")  # es. "Score! World Goals 2025-06-25", "mp4"
    if not stem_after:
        return result

    # Gestisci suffisso "-thumb" (thumbnail): separalo prima di analizzare il titolo
    thumb_suffix = ""
    clean_stem = stem_after
    if clean_stem.endswith("-thumb"):
        thumb_suffix = "-thumb"
        clean_stem = clean_stem[:-len(thumb_suffix)]

    # Separa titolo da eventuale data in coda (YYYY-MM-DD)
    date_match = re.search(r"\s+\d{4}-\d{2}-\d{2}$", clean_stem)
    title_part = clean_stem[:date_match.start()] if date_match else clean_stem
    date_suffix = date_match.group(0) if date_match else ""

    old_lower = old.lower()
    title_lower = title_part.lower()
    # Sostituisci se il titolo corrisponde al vecchio nome (esatto o variante DLC)
    if (title_lower == old_lower
            or title_lower.startswith(old_lower + " ")
            or title_lower.startswith(old_lower + ":")):
        title_part = new

    new_stem_after = title_part + date_suffix + thumb_suffix + "." + ext
    return result[: m.end()] + " " + new_stem_after


def _replace_episode_number(filename: str, new_ep: int) -> str:
    return _EPISODE_RE.sub(lambda m: f"S{m.group(1)}E{new_ep:02d}", filename, count=1)


def _group_by_episode(season_dir: Path) -> dict[int, list[Path]]:
    groups: dict[int, list[Path]] = {}
    for f in season_dir.iterdir():
        m = _EPISODE_RE.search(f.name)
        ep = int(m.group(2)) if m else 0
        groups.setdefault(ep, []).append(f)
    return groups


def _next_episode_number(season_dir: Path) -> int:
    if not season_dir.exists():
        return 1
    return max(
        (int(m.group(2)) for f in season_dir.iterdir() if (m := _EPISODE_RE.search(f.name))),
        default=0,
    ) + 1


def _update_tvshow_nfo(txn: Transaction, path: Path, old: str, new: str) -> None:
    if not path.exists():
        return
    content = path.read_text(encoding="utf-8")
    updated = (
        content
        .replace(f"<title>{old}</title>", f"<title>{new}</title>")
        .replace(f"Raccolta di clip di {old}.", f"Raccolta di clip di {new}.")
    )
    if updated != content:
        txn.write_file(path, updated)
        logger.info("    tvshow.nfo aggiornato")


def _update_episode_nfo(txn: Transaction, path: Path, old: str, new: str,
                        new_episode: int | None = None) -> None:
    content = path.read_text(encoding="utf-8")
    updated = content
    # Aggiorna showtitle con il nuovo nome (qualsiasi fosse il valore precedente)
    updated = re.sub(r"<showtitle>[^<]*</showtitle>", f"<showtitle>{new}</showtitle>", updated)
    # Aggiorna il numero episodio se fornito (necessario dopo merge con renumbering)
    if new_episode is not None:
        updated = re.sub(r"<episode>\d+</episode>", f"<episode>{new_episode}</episode>", updated)
    # Aggiorna <title> se era uguale al vecchio nome gioco (fallback senza descrizione)
    title_m = re.search(r"<title>([^<]*)</title>", updated)
    if title_m:
        current_title = title_m.group(1).strip()
        if current_title == old or current_title.startswith(f"{old}:") or current_title.startswith(f"{old} -"):
            updated = re.sub(r"<title>[^<]*</title>", f"<title>{new}</title>", updated)
    if updated != content:
        txn.write_file(path, updated)


def _update_processed_log(
    txn: Transaction,
    log_path: Path,
    log_preimage: bytes | None,
    updated_data: dict | None,
) -> None:
    """Applica l'update gia validato, rilevando modifiche concorrenti del registro."""
    if log_preimage is None:
        # Contratto legacy: un registro assente non viene creato dal ramo --fix.
        try:
            log_path.lstat()
        except FileNotFoundError:
            return
        except OSError as e:
            raise ProcessedLogError(
                f"Impossibile verificare il registro duplicati ({log_path}): {e}"
            ) from e
        raise ProcessedLogError(
            f"Registro duplicati creato durante l'operazione: {log_path}"
        )

    if updated_data is None:
        return

    try:
        current = log_path.read_bytes()
    except OSError as e:
        raise ProcessedLogError(
            f"Impossibile rileggere il registro duplicati ({log_path}): {e}"
        ) from e
    if current != log_preimage:
        raise ProcessedLogError(
            f"Registro duplicati modificato durante l'operazione: {log_path}"
        )

    content = json.dumps(updated_data, indent=2, ensure_ascii=False).encode("utf-8")
    txn.write_bytes(log_path, content, log_preimage, label="processed.json")
