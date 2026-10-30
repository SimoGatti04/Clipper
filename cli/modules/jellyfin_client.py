"""
Client Jellyfin per notificare aggiornamenti alla libreria.

Operazioni:
  - refresh_library()             — scansione della libreria Clips
  - refresh_series(path)          — refresh di una singola serie (per cartella)
  - trigger_and_wait_scan()       — avvia 'Scansione della libreria' e aspetta il completamento
  - cleanup_empty_seasons()       — elimina stagioni vuote/sconosciute dal DB Jellyfin

NOTA DI SICUREZZA: questo modulo non chiama mai DELETE su item con file su disco.
  cleanup_empty_seasons() elimina solo stagioni virtuali (Path=None, episodi=0).
"""

import logging
import time

import requests

logger = logging.getLogger(__name__)

_TIMEOUT = 30


def _headers(api_key: str) -> dict:
    return {"X-Emby-Token": api_key, "Content-Type": "application/json"}


def _base(config: dict) -> tuple[str, str] | None:
    """Ritorna (base_url, api_key) o None se Jellyfin non è configurato."""
    jf = config.get("jellyfin", {})
    url = jf.get("url", "").rstrip("/")
    key = jf.get("api_key", "")
    if not url or not key:
        return None
    return url, key


# ---------------------------------------------------------------------------
# Trova la libreria "Clips"
# ---------------------------------------------------------------------------

def _find_clips_library_id(base: str, api_key: str) -> str | None:
    """Trova l'ID della virtual folder che punta alla libreria Clips."""
    try:
        r = requests.get(
            f"{base}/Library/VirtualFolders",
            headers=_headers(api_key),
            timeout=_TIMEOUT,
        )
        r.raise_for_status()
        library_path_fragment = "Media/Clips"
        for folder in r.json():
            for loc in folder.get("Locations", []):
                if library_path_fragment in loc.replace("\\", "/"):
                    return folder["ItemId"]
    except Exception as e:
        logger.debug("Impossibile trovare libreria Clips: %s", e)
    return None


# ---------------------------------------------------------------------------
# Refresh
# ---------------------------------------------------------------------------

def refresh_library(config: dict) -> bool:
    """
    Avvia una scansione della libreria Clips in Jellyfin.
    Ritorna True se la richiesta è stata accettata.
    """
    creds = _base(config)
    if not creds:
        return False
    base, api_key = creds

    try:
        lib_id = _find_clips_library_id(base, api_key)
        if lib_id:
            r = requests.post(
                f"{base}/Items/{lib_id}/Refresh",
                headers=_headers(api_key),
                params={"Recursive": "true", "MetadataRefreshMode": "Default",
                        "ImageRefreshMode": "Default"},
                timeout=_TIMEOUT,
            )
        else:
            r = requests.post(
                f"{base}/Library/Refresh",
                headers=_headers(api_key),
                timeout=_TIMEOUT,
            )
        r.raise_for_status()
        logger.info("Jellyfin: refresh libreria avviato")
        return True
    except requests.RequestException as e:
        logger.warning("Jellyfin refresh fallito: %s", e)
        return False


def refresh_series(series_path_name: str, config: dict) -> bool:
    """
    Fa il refresh di una singola serie cercandola per nome cartella.
    Ritorna True se trovata e refreshata.
    """
    creds = _base(config)
    if not creds:
        return False
    base, api_key = creds

    try:
        r = requests.get(
            f"{base}/Items",
            headers=_headers(api_key),
            params={
                "searchTerm": series_path_name,
                "IncludeItemTypes": "Series",
                "Recursive": "true",
                "Fields": "Path",
            },
            timeout=_TIMEOUT,
        )
        r.raise_for_status()
        items = r.json().get("Items", [])

        target = None
        for item in items:
            path = item.get("Path", "").replace("\\", "/")
            if path.rstrip("/").endswith(f"/{series_path_name}"):
                target = item
                break

        if not target:
            logger.debug("Jellyfin: serie '%s' non trovata", series_path_name)
            return False

        series_id = target["Id"]
        r2 = requests.post(
            f"{base}/Items/{series_id}/Refresh",
            headers=_headers(api_key),
            params={"Recursive": "true", "MetadataRefreshMode": "Default",
                    "ImageRefreshMode": "Default"},
            timeout=_TIMEOUT,
        )
        r2.raise_for_status()
        logger.info("Jellyfin: refresh serie '%s' avviato", series_path_name)
        return True

    except requests.RequestException as e:
        logger.warning("Jellyfin refresh serie '%s' fallito: %s", series_path_name, e)
        return False


def refresh_series_episodes(series_path_name: str, config: dict) -> int:
    """
    Refresh individuale di ogni episodio di una serie via Jellyfin API.
    FullRefresh + ReplaceAllMetadata forza la rilettura dell'NFO anche per
    episodi già presenti nel DB con metadati stale (es. dopo un merge/rename).
    Ritorna il numero di episodi refreshati.
    """
    creds = _base(config)
    if not creds:
        return 0
    base, api_key = creds

    try:
        r = requests.get(
            f"{base}/Items",
            headers=_headers(api_key),
            params={
                "searchTerm": series_path_name,
                "IncludeItemTypes": "Series",
                "Recursive": "true",
                "Fields": "Path",
            },
            timeout=_TIMEOUT,
        )
        r.raise_for_status()
        items = r.json().get("Items", [])

        target = None
        for item in items:
            path = item.get("Path", "").replace("\\", "/")
            if path.rstrip("/").endswith(f"/{series_path_name}"):
                target = item
                break

        if not target:
            logger.debug("Jellyfin: serie '%s' non trovata per refresh episodi", series_path_name)
            return 0

        series_id = target["Id"]
        r2 = requests.get(
            f"{base}/Items",
            headers=_headers(api_key),
            params={
                "ParentId": series_id,
                "IncludeItemTypes": "Episode",
                "Recursive": "true",
                "Limit": 500,
            },
            timeout=_TIMEOUT,
        )
        r2.raise_for_status()
        episodes = r2.json().get("Items", [])

        refreshed = 0
        for ep in episodes:
            try:
                r3 = requests.post(
                    f"{base}/Items/{ep['Id']}/Refresh",
                    headers=_headers(api_key),
                    params={"MetadataRefreshMode": "FullRefresh", "ReplaceAllMetadata": "true"},
                    timeout=_TIMEOUT,
                )
                if r3.ok:
                    refreshed += 1
            except requests.RequestException:
                pass

        logger.info("Jellyfin: refresh %d episodi per '%s'", refreshed, series_path_name)
        return refreshed

    except requests.RequestException as e:
        logger.warning("Jellyfin refresh episodi '%s' fallito: %s", series_path_name, e)
        return 0


# ---------------------------------------------------------------------------
# Scansione libreria con attesa completamento
# ---------------------------------------------------------------------------

def _find_scan_task_id(base: str, api_key: str) -> str | None:
    """Trova l'ID del task 'Scansione della libreria'."""
    try:
        r = requests.get(f"{base}/ScheduledTasks", headers=_headers(api_key), timeout=10)
        r.raise_for_status()
        for task in r.json():
            name = task.get("Name", "").lower()
            if "scansione" in name or ("scan" in name and "library" in name):
                return task["Id"]
    except requests.RequestException:
        pass
    return None


def trigger_and_wait_scan(config: dict, timeout: int = 300) -> bool:
    """
    Avvia il task 'Scansione della libreria' di Jellyfin e aspetta che finisca.
    Ritorna True se completato, False se timeout o errore.
    """
    creds = _base(config)
    if not creds:
        return True
    base, api_key = creds

    task_id = _find_scan_task_id(base, api_key)
    if not task_id:
        logger.debug("Task scansione non trovato, uso refresh standard")
        return False

    try:
        r = requests.post(
            f"{base}/ScheduledTasks/Running/{task_id}",
            headers=_headers(api_key),
            timeout=_TIMEOUT,
        )
        r.raise_for_status()
        logger.info("Jellyfin: scansione libreria avviata (task)")
    except requests.RequestException as e:
        logger.warning("Jellyfin: impossibile avviare task scansione: %s", e)
        return False

    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(5)
        try:
            r = requests.get(f"{base}/ScheduledTasks/{task_id}", headers=_headers(api_key), timeout=10)
            r.raise_for_status()
            state = r.json().get("State", "")
            logger.debug("Jellyfin: task scansione stato=%s", state)
            if state in ("Idle", "Completed"):
                logger.info("Jellyfin: scansione completata")
                return True
        except requests.RequestException:
            pass

    logger.warning("Jellyfin: timeout attesa scansione (%ds)", timeout)
    return False


# ---------------------------------------------------------------------------
# Cleanup stagioni vuote / sconosciute
# ---------------------------------------------------------------------------

def cleanup_empty_seasons(config: dict) -> int:
    """
    Rimuove dal database Jellyfin le stagioni vuote senza path su disco
    (tipicamente 'Stagione sconosciuta') — solo per le serie della libreria Clips.
    Elimina SOLO stagioni virtuali (Path=None, episodi=0): non tocca mai file su disco.
    Ritorna il numero di stagioni eliminate.
    """
    creds = _base(config)
    if not creds:
        return 0
    base, api_key = creds

    # Restringe alle serie nella libreria Clips (evita di toccare altre librerie)
    lib_id = _find_clips_library_id(base, api_key)

    removed = 0
    try:
        params = {"IncludeItemTypes": "Series", "Recursive": "true",
                  "Fields": "Path", "Limit": 500}
        if lib_id:
            params["ParentId"] = lib_id
        r = requests.get(
            f"{base}/Items",
            headers=_headers(api_key),
            params=params,
            timeout=_TIMEOUT,
        )
        r.raise_for_status()
        series_list = r.json().get("Items", [])

        for series in series_list:
            series_id = series["Id"]
            series_name = series["Name"]

            r2 = requests.get(
                f"{base}/Shows/{series_id}/Seasons",
                headers=_headers(api_key),
                params={"Fields": "Path"},
                timeout=_TIMEOUT,
            )
            r2.raise_for_status()
            seasons = r2.json().get("Items", [])

            for season in seasons:
                season_id = season["Id"]
                has_path = bool(season.get("Path"))

                # Salta stagioni con path su disco — non le tocchiamo mai
                if has_path:
                    continue

                r3 = requests.get(
                    f"{base}/Items",
                    headers=_headers(api_key),
                    params={"ParentId": season_id, "Limit": 1},
                    timeout=_TIMEOUT,
                )
                r3.raise_for_status()
                ep_count = r3.json().get("TotalRecordCount", 0)

                if ep_count == 0:
                    r4 = requests.delete(
                        f"{base}/Items/{season_id}",
                        headers=_headers(api_key),
                        timeout=_TIMEOUT,
                    )
                    if r4.ok:
                        logger.info("Jellyfin: rimossa stagione vuota '%s' da '%s'",
                                    season["Name"], series_name)
                        removed += 1
                    else:
                        logger.debug("Jellyfin: impossibile rimuovere stagione %s: %s",
                                     season_id, r4.status_code)

    except requests.RequestException as e:
        logger.warning("Jellyfin cleanup stagioni fallito: %s", e)

    return removed
