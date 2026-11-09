"""Safe-by-default, single synthetic Fireshare upload smoke runner.

Dry-run is offline. Live execution requires --execute and the approved URL.
Recovery performs only bounded GET/DELETE operations; it never uploads.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

CLI_ROOT = Path(__file__).resolve().parents[1]
if str(CLI_ROOT) not in sys.path:
    sys.path.insert(0, str(CLI_ROOT))

import requests
import yaml

APPROVED_URL = "https://clip.simogatti.it"
MAX_WAIT_READS = 5
READ_DELAY_SECONDS = 2


def _atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as f:
            tmp = Path(f.name)
            json.dump(value, f, ensure_ascii=True, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        if os.name != "nt":
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    except Exception:
        if tmp:
            tmp.unlink(missing_ok=True)
        raise


def _is_approved(url: str) -> bool:
    p = urlsplit(url)
    return (p.scheme == "https" and p.hostname == urlsplit(APPROVED_URL).hostname
            and p.port in (None, 443) and not p.username and not p.password
            and p.path in ("", "/") and not p.query and not p.fragment)


def _read_credentials(path: Path) -> tuple[str, str]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    fs = data.get("fireshare") if isinstance(data, dict) else None
    if not isinstance(fs, dict) or not fs.get("username") or not fs.get("password"):
        raise ValueError("config Fireshare incompleta")
    return str(fs["username"]), str(fs["password"])


def _synthetic_mp4(path: Path, nonce: str) -> None:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
           "color=c=0x314159:s=160x90:r=12:d=1", "-an", "-c:v", "libx264", "-threads", "1",
           "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-metadata",
           f"comment=clipper-synthetic-{nonce}", "-y", str(path)]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    if not path.is_file() or path.stat().st_size <= 0 or f"clipper-synthetic-{nonce}".encode() not in path.read_bytes()[:16 * 1024 * 1024]:
        raise RuntimeError("file sintetico non valido o marker non verificabile")


def _explicit_version_mismatch(payload) -> bool:
    """Reject an explicit incompatible version without guessing absent version routes."""
    if not isinstance(payload, dict):
        return False
    for key in ("version", "api_version"):
        if key in payload and str(payload[key]) != "1.9.0":
            return True
    return False


def _permission_flags(payload) -> tuple[bool, bool]:
    """Interpret the Fireshare v1.9.0 authenticated ``/api/loggedin`` schema.

    That route returns ``authenticated``, ``admin`` and a list of granted
    permission keys. Admins bypass route permission checks upstream; regular
    users need explicit upload and delete-own/delete-any grants.
    """
    if not isinstance(payload, dict):
        return False, False
    if payload.get("authenticated") is not True:
        return False, False
    admin = payload.get("admin")
    permissions = payload.get("permissions")
    if type(admin) is not bool or not isinstance(permissions, list):
        return False, False
    if any(not isinstance(permission, str) for permission in permissions):
        return False, False
    if admin:
        return True, True
    grants = set(permissions)
    return "upload" in grants, bool({"delete_own", "delete_any"} & grants)


def _get_details(session, video_id: str):
    return session.get(f"{APPROVED_URL}/api/video/details/{video_id}", timeout=10)


def _provenance(details: dict, video_id: str, filename: str, title: str) -> bool:
    if details.get("video_id") != video_id:
        return False
    remote_path = details.get("path")
    info = details.get("info")
    return (isinstance(remote_path, str) and Path(remote_path).name == filename
            and isinstance(info, dict) and info.get("title") == title)


def _cleanup(session, journal: dict, save: Callable[[dict], None], sleep=time.sleep) -> bool:
    """Delete only the computed ID after durable absent-preflight + upload intent."""
    if (not journal.get("preflight_absent") or not journal.get("upload_attempt_started")
            or not journal.get("upload_post_started")):
        journal["cleanup"] = "not_eligible"
        save(journal)
        return False
    journal["cleanup"] = "reconciling"
    save(journal)
    # A 404 after upload is ambiguous: bounded GETs may observe asynchronous indexing.
    visible = False
    for index in range(MAX_WAIT_READS):
        try:
            response = _get_details(session, journal["video_id"])
        except requests.RequestException:
            response = None
        if response is not None and response.status_code == 200:
            try:
                body = response.json()
            except ValueError:
                body = None
            if isinstance(body, dict) and _provenance(body, journal["video_id"], journal["filename"], journal["title"]):
                visible = True
                break
            journal["cleanup"] = "unknown_provenance"
            save(journal)
            return False
        if response is not None and response.status_code not in (404,):
            journal["cleanup"] = f"unknown_get_{response.status_code}"
            save(journal)
            return False
        if index + 1 < MAX_WAIT_READS:
            sleep(READ_DELAY_SECONDS)
    # The exact ID was absent immediately before our sole upload and derives from
    # this nonce-marked file. Delete that ID even if indexing remains delayed.
    journal["cleanup"] = "delete_started"
    save(journal)
    try:
        deleted = session.delete(f"{APPROVED_URL}/api/video/delete/{journal['video_id']}", timeout=15)
    except requests.RequestException:
        journal["cleanup"] = "delete_unknown"
        save(journal)
        return False
    journal["delete_http"] = deleted.status_code
    if deleted.status_code not in (200, 202, 204, 404):
        journal["cleanup"] = "delete_failed"
        save(journal)
        return False
    # A successful delete response is not sufficient: require several bounded
    # absent reads. This is bounded evidence, not a guarantee against later indexing.
    for index in range(MAX_WAIT_READS):
        try:
            check = _get_details(session, journal["video_id"])
        except requests.RequestException:
            journal["cleanup"] = "absence_unknown"
            save(journal)
            return False
        if check.status_code != 404:
            journal["cleanup"] = "absence_unconfirmed"
            save(journal)
            return False
        if index + 1 < MAX_WAIT_READS:
            sleep(READ_DELAY_SECONDS)
    journal["cleanup"] = "bounded_absence_verified"
    save(journal)
    return True


class SmokeFailure(Exception):
    """Internal, non-sensitive preflight failure code."""
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _error_code(exc: Exception, stage: str) -> str:
    if isinstance(exc, SmokeFailure):
        return exc.code
    if isinstance(exc, requests.RequestException):
        if stage == "client_login" and isinstance(exc, requests.HTTPError):
            return "auth_http"
        return "network_error"
    return {
        "config_read": "config_invalid",
        "video_generation": "mp4_generation_failed",
        "hash": "hash_unavailable",
        "client_login": "client_login_failed",
        "authenticated_permission_check": "permission_schema",
        "preupload_absence_check": "remote_absence_unknown",
        "journal_recorded": "journal_write_failed",
        "upload_attempt_started": "upload_outcome_unknown",
        "indexing_metadata": "upload_outcome_unknown",
        "dedup_rerun": "rerun_failed",
        "cleanup": "cleanup_unknown",
    }.get(stage, "runner_error")


def execute(config_path: Path, root: Path, *, client_factory=None, sleep=time.sleep) -> dict:
    stage = "config_read"
    try:
        username, password = _read_credentials(config_path)
    except FileNotFoundError:
        return {"result": "PREFLIGHT_FAILED", "stage": stage, "error_code": "config_missing"}
    except Exception as exc:
        return {"result": "PREFLIGHT_FAILED", "stage": stage,
                "error_code": _error_code(exc, stage)}

    from modules.fireshare_client import FireshareClient
    client_factory = client_factory or FireshareClient
    nonce = secrets.token_hex(12)
    work = root / ".private" / f"clipper-live-smoke-{nonce}"
    try:
        work.mkdir(parents=True, mode=0o700, exist_ok=False)
    except Exception as exc:
        return {"result": "PREFLIGHT_FAILED", "stage": "workspace_setup",
                "error_code": "staging_unavailable"}
    video = work / f"clipper-smoke-20261108-{nonce}.mp4"
    journal_path = work / "recovery.json"
    client = None
    upload_invoked = False
    j = {"format": 1, "nonce": nonce, "state": "preparing", "stage": stage,
         "preflight_absent": False, "upload_attempt_started": False,
         "upload_post_started": False,
         "filename": video.name, "title": f"Clipper synthetic test {nonce}",
         "recorded_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
         "created_at": datetime.now(timezone.utc).isoformat(), "idempotency_key": nonce}
    def save(value):
        try:
            _atomic_json(journal_path, value)
        except OSError as exc:
            raise SmokeFailure("journal_write_failed") from exc
    try:
        stage = "video_generation"
        j["stage"] = stage
        save(j)
        _synthetic_mp4(video, nonce)
        j["size"] = video.stat().st_size

        stage = "hash"
        j["stage"] = stage
        video_id = FireshareClient._compute_video_id(video)
        if not video_id or len(video_id) != 32:
            raise SmokeFailure("hash_unavailable")
        j["video_id"] = video_id
        save(j)

        if not _is_approved(APPROVED_URL):
            raise SmokeFailure("endpoint_not_approved")
        logging.getLogger("modules.fireshare_client").setLevel(logging.CRITICAL)
        stage = "client_login"
        j["stage"] = stage
        client = client_factory(APPROVED_URL, username, password,
                                upload_journal_path=work / "client-journal.json")
        session = client.session

        stage = "authenticated_permission_check"
        j["stage"] = stage
        try:
            auth = session.get(f"{APPROVED_URL}/api/loggedin", timeout=10)
        except requests.RequestException as exc:
            raise SmokeFailure("network_error") from exc
        if auth.status_code in (401, 403):
            raise SmokeFailure("auth_http")
        if auth.status_code != 200:
            raise SmokeFailure("permission_check_http")
        try:
            auth_json = auth.json()
        except ValueError as exc:
            raise SmokeFailure("permission_schema") from exc
        if _explicit_version_mismatch(auth_json):
            raise SmokeFailure("api_version_mismatch")
        upload_allowed, delete_allowed = _permission_flags(auth_json)
        if not upload_allowed or not delete_allowed:
            raise SmokeFailure("permission_schema")

        stage = "preupload_absence_check"
        j["stage"] = stage
        try:
            before = _get_details(session, video_id)
        except requests.RequestException as exc:
            raise SmokeFailure("network_error") from exc
        if before.status_code == 200:
            raise SmokeFailure("video_already_exists")
        if before.status_code != 404:
            if before.status_code in (401, 403):
                raise SmokeFailure("auth_http")
            raise SmokeFailure("remote_absence_unknown")

        stage = "journal_recorded"
        j.update(preflight_absent=True, state="preflight_absent", stage=stage)
        save(j)

        stage = "upload_attempt_started"
        j.update(upload_attempt_started=True, state=stage, stage=stage)
        save(j)  # Durable before FireshareClient can make its first chunk POST.
        upload_invoked = True
        original_post = session.post
        counts = {"chunk_posts": 0, "statuses": []}
        def count_post(url, *args, **kwargs):
            if urlsplit(str(url)).path == "/api/uploadChunked":
                # Durable may-have-started marker before control passes to requests.
                counts["chunk_posts"] += 1
                j["upload_post_started"] = True
                j["chunk_posts"] = counts["chunk_posts"]
                j["state"] = "upload_post_may_have_started"
                try:
                    save(j)
                except Exception:
                    j["upload_post_started"] = False
                    j["chunk_posts"] = 0
                    counts["chunk_posts"] = 0
                    raise
                response = original_post(url, *args, **kwargs)
                counts["statuses"].append(response.status_code)
                j["upload_http_statuses"] = counts["statuses"]
                save(j)
                return response
            return original_post(url, *args, **kwargs)
        session.post = count_post

        result = client.upload(video, video.name, title=j["title"],
                               recorded_at=datetime.fromisoformat(j["recorded_at"]), game_name=None)
        if counts["chunk_posts"] == 0:
            j.update(stage=stage, state="upload_not_started", run_status="local_failure")
            save(j)
            client.session.close()
            client = None
            shutil.rmtree(work)
            return {"result": "LOCAL_UPLOAD_NOT_STARTED", "stage": stage,
                    "error_code": "no_chunk_post", "staging": "removed"}

        stage = "indexing_metadata"
        result_status = result.status if result.status in {"ok", "partial", "error"} else "unknown"
        video_id_matches = result.video_id == video_id
        verification_skip_reason = (
            "none" if result_status == "ok" and video_id_matches else
            "client_status_not_ok" if result_status != "ok" else
            "video_id_mismatch"
        )
        allowed_failure_stages = {
            "recovery_readback", "chunk_upload", "upload_acceptance",
            "journal_acceptance", "indexing", "metadata_update",
            "game_link", "journal_finalization",
        }
        client_failure_stage = getattr(result, "failure_stage", None)
        if client_failure_stage not in allowed_failure_stages:
            client_failure_stage = None
        j.update(stage=stage, chunk_posts=counts["chunk_posts"],
                 upload_http_statuses=counts["statuses"], accepted_201=201 in counts["statuses"],
                 indexed=bool(result.indexed), already_present=bool(result.already_present),
                 client_state=result_status, client_failure_stage=client_failure_stage,
                 video_id_matches=video_id_matches,
                 verification_skip_reason=verification_skip_reason,
                 metadata_verified=False, metadata_verification="not_run",
                 rerun_no_upload=False, rerun_verification="not_run")
        save(j)
        if result_status == "ok" and video_id_matches:
            j["state"] = "finalized"
            save(j)
            stage = "dedup_rerun"
            j["stage"] = stage
            prior = counts["chunk_posts"]
            rerun = client.upload(video, video.name, title=j["title"],
                                  recorded_at=datetime.fromisoformat(j["recorded_at"]), game_name=None)
            j["rerun_state"] = rerun.status
            j["rerun_added_chunk_posts"] = counts["chunk_posts"] - prior
            j["finalized_monotone"] = j["rerun_added_chunk_posts"] == 0 and rerun.status == "ok"
            j["rerun_no_upload"] = j["finalized_monotone"]
            j["rerun_verification"] = "verified" if j["finalized_monotone"] else "failed"
            save(j)
            if j["finalized_monotone"]:
                details = _get_details(session, video_id)
                try:
                    body = details.json()
                except ValueError:
                    body = None
                j["metadata_verified"] = (details.status_code == 200
                    and isinstance(body, dict)
                    and _provenance(body, video_id, video.name, j["title"])
                    and body.get("recorded_at") == datetime.fromisoformat(
                        j["recorded_at"]).replace(tzinfo=None).isoformat())
                j["metadata_verification"] = "verified" if j["metadata_verified"] else "failed"
            save(j)

        stage = "cleanup"
        j["stage"] = stage
        clean = _cleanup(session, j, save, sleep=sleep)
        j["result"] = "PASS" if j.get("accepted_201") and not j.get("already_present") and j.get("indexed") and j.get("metadata_verified") and j.get("finalized_monotone") and clean else "PARTIAL"
        save(j)
        if clean:
            client.session.close()
            client = None
            shutil.rmtree(work)
            return {"result": j["result"], "stage": "complete",
                    "accepted_201": bool(j.get("accepted_201")), "indexed": bool(j.get("indexed")),
                    "client_status": j.get("client_state", "unknown"),
                    "client_failure_stage": j.get("client_failure_stage"),
                    "video_id_matches": bool(j.get("video_id_matches")),
                    "verification_skip_reason": j.get("verification_skip_reason", "unknown"),
                    "metadata_verified": bool(j.get("metadata_verified")),
                    "metadata_verification": j.get("metadata_verification", "not_run"),
                    "rerun_no_upload": bool(j.get("rerun_no_upload")),
                    "rerun_verification": j.get("rerun_verification", "not_run"),
                    "cleanup": "bounded_absence_verified", "game": "skipped", "staging": "removed"}
        return {"result": "POSSIBLE_RESIDUAL", "stage": stage,
                "error_code": "cleanup_unknown", "recovery": "journal retained privately"}
    except KeyboardInterrupt:
        j["run_status"] = "interrupted"
        j["stage"] = stage
        if not j.get("upload_post_started"):
            j["state"] = "interrupted_before_upload"
        try:
            save(j)
        except Exception:
            pass
        if not j.get("upload_post_started"):
            shutil.rmtree(work)
            return {"result": "INTERRUPTED_BEFORE_UPLOAD", "stage": stage,
                    "error_code": "interrupted", "staging": "removed"}
        clean = False
        if client is not None:
            try:
                clean = _cleanup(client.session, j, save, sleep=sleep)
            except Exception:
                j["cleanup"] = "interrupted_unknown"
                save(j)
        if clean:
            shutil.rmtree(work)
            return {"result": "INTERRUPTED_CLEANED", "stage": stage,
                    "error_code": "interrupted", "staging": "removed"}
        return {"result": "POSSIBLE_RESIDUAL", "stage": stage,
                "error_code": "interrupted", "recovery": "journal retained privately"}
    except Exception as exc:
        code = _error_code(exc, stage)
        j["stage"] = stage
        j["error_code"] = code
        j["run_status"] = "failed_or_unknown"
        if not upload_invoked:
            j["state"] = "preflight_failed"
        try:
            save(j)
        except Exception:
            code = "journal_write_failed"
        if client is not None and upload_invoked and j.get("upload_post_started") is True:
            try:
                clean = _cleanup(client.session, j, save, sleep=sleep)
                if clean:
                    client.session.close()
                    client = None
                    shutil.rmtree(work)
                    return {"result": "FAIL_CLEANED", "stage": stage,
                            "error_code": code, "staging": "removed"}
            except Exception:
                pass
        if not j.get("upload_post_started"):
            shutil.rmtree(work)
            result = "LOCAL_UPLOAD_NOT_STARTED" if upload_invoked else "PREFLIGHT_FAILED"
            return {"result": result, "stage": stage,
                    "error_code": code, "staging": "removed"}
        return {"result": "POSSIBLE_RESIDUAL", "stage": stage,
                "error_code": code, "recovery": "journal retained privately"}
    finally:
        if client is not None:
            client.session.close()

def recover(journal_path: Path, config_path: Path, root: Path, *, client_factory=None, sleep=time.sleep) -> dict:
    """Resume cleanup only. This operation never calls upload()."""
    from modules.fireshare_client import FireshareClient
    client_factory = client_factory or FireshareClient
    journal_path = journal_path.resolve()
    private_root = (root / ".private").resolve()
    if private_root not in journal_path.parents or journal_path.name != "recovery.json":
        raise ValueError("journal fuori dal formato/ambito .private atteso")
    j = json.loads(journal_path.read_text(encoding="utf-8"))
    nonce = j.get("nonce", "")
    video = journal_path.parent / j.get("filename", "")
    required = (j.get("format") == 1 and j.get("preflight_absent") is True
                and j.get("upload_attempt_started") is True
                and j.get("upload_post_started") is True
                and len(j.get("video_id", "")) == 32
                and isinstance(nonce, str) and len(nonce) == 24
                and journal_path.parent.name == f"clipper-live-smoke-{nonce}"
                and j.get("filename") == f"clipper-smoke-20261108-{nonce}.mp4"
                and j.get("title") == f"Clipper synthetic test {nonce}"
                and video.is_file() and not video.is_symlink()
                and video.resolve().parent == journal_path.parent
                and video.stat().st_size == j.get("size")
                and f"clipper-synthetic-{nonce}".encode() in video.read_bytes()[:16 * 1024 * 1024])
    if not required:
        raise ValueError("journal recovery incompleto/non verificabile")
    from modules.fireshare_client import FireshareClient
    if FireshareClient._compute_video_id(video) != j["video_id"]:
        raise ValueError("journal/video identity mismatch")
    username, password = _read_credentials(config_path)
    client = client_factory(APPROVED_URL, username, password, upload_journal_path=journal_path.parent / "client-journal.json")
    try:
        clean = _cleanup(client.session, j, lambda value: _atomic_json(journal_path, value), sleep=sleep)
        if clean:
            shutil.rmtree(journal_path.parent)
            return {"result": "CLEANED", "upload_performed": False, "staging": "removed"}
        return {"result": "UNKNOWN_POSSIBLE_RESIDUAL", "upload_performed": False, "recovery": "journal retained privately"}
    finally:
        client.session.close()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", type=Path, default=Path(".private/legacy/originale/config.yaml"))
    p.add_argument("--execute", action="store_true", help="esegue un singolo upload sintetico (altrimenti solo dry-run offline)")
    p.add_argument("--recover", type=Path, help="journal recovery: solo GET/DELETE, mai upload")
    args = p.parse_args(argv)
    root = Path(__file__).resolve().parents[2]
    config = args.config if args.config.is_absolute() else root / args.config
    if not args.execute and args.recover is None:
        print("DRY_RUN: nessuna rete; per l'esecuzione live usare --execute")
        return 0
    if args.recover is not None:
        try:
            result = recover(args.recover, config, root)
        except Exception as exc:
            code = "network_error" if isinstance(exc, requests.RequestException) else "recovery_failed"
            result = {"result": "RECOVERY_FAILED", "stage": "recovery", "error_code": code}
    else:
        result = execute(config, root)
    print(json.dumps(result, sort_keys=True))
    return 0 if result.get("result") in ("PASS", "CLEANED") else 2


if __name__ == "__main__":
    raise SystemExit(main())
