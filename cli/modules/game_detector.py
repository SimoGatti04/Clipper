"""
Rilevamento e validazione nome gioco.

Flusso:
  1. validate_game_igdb()  — cerca il nome su IGDB (database ufficiale)
                             richiede igdb.client_id + igdb.client_secret in config.yaml
  2. detect_game()         — fallback vision: analisi frame con gemma3:12b
"""

import base64
import io
import logging
import shutil
import time
from pathlib import Path

import requests
from PIL import Image

logger = logging.getLogger(__name__)

# Cache token OAuth Twitch in memoria (valido ~60 giorni, rinfrescato automaticamente)
_igdb_token: dict = {"access_token": None, "expires_at": 0.0}

# Categorie IGDB da escludere (DLC, espansioni, bundle, ecc.)
# 0=main, 1=dlc, 2=expansion, 3=bundle, 5=mod, 6=episode, 7=season, 13=pack, 14=update
_IGDB_NON_GAME_CATEGORIES = {1, 2, 3, 5, 6, 7, 13, 14}


# ---------------------------------------------------------------------------
# IGDB validation
# ---------------------------------------------------------------------------

def _get_igdb_token(client_id: str, client_secret: str) -> str:
    """Ottiene (o rinnova) il token OAuth Twitch per IGDB."""
    global _igdb_token
    if _igdb_token["access_token"] and time.time() < _igdb_token["expires_at"] - 60:
        return _igdb_token["access_token"]

    resp = requests.post(
        "https://id.twitch.tv/oauth2/token",
        params={
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "client_credentials",
        },
        timeout=10,
    )
    resp.raise_for_status()
    data = resp.json()
    _igdb_token = {
        "access_token": data["access_token"],
        "expires_at": time.time() + data["expires_in"],
    }
    logger.debug("Token IGDB rinnovato")
    return _igdb_token["access_token"]


def validate_game_igdb(name: str, config: dict) -> str | None:
    """
    Cerca il nome su IGDB e ritorna il titolo ufficiale se trovato, None altrimenti.
    Usa una ricerca fuzzy: accetta il risultato se il nome restituito è sufficientemente
    simile alla query (evita falsi positivi su query molto generiche).
    """
    igdb_cfg = config.get("igdb", {})
    client_id = igdb_cfg.get("client_id", "")
    client_secret = igdb_cfg.get("client_secret", "")
    if not client_id or not client_secret:
        return None  # IGDB non configurato

    try:
        token = _get_igdb_token(client_id, client_secret)
        # Normalizza CamelCase prima di cercare su IGDB
        query = _split_camel(name)
        resp = requests.post(
            "https://api.igdb.com/v4/games",
            headers={
                "Client-ID": client_id,
                "Authorization": f"Bearer {token}",
            },
            data=f'search "{query}"; fields name,category; limit 20;',
            timeout=10,
        )
        resp.raise_for_status()
        results = resp.json()

        if not results:
            logger.debug("IGDB: nessun risultato per '%s'", name)
            return None

        # Filtra DLC/espansioni — se la categoria manca, trattalo come main game
        main = [r for r in results if r.get("category", 0) not in _IGDB_NON_GAME_CATEGORIES]
        candidates = main if main else results  # fallback se tutto filtrato

        # Cerca prima un match esatto (case-insensitive) sia sul nome originale che sul camel-split
        for check in (name, query):
            check_lower = check.lower().strip()
            for r in candidates:
                if r["name"].lower().strip() == check_lower:
                    logger.info("IGDB (exact): '%s' → '%s'", name, r["name"])
                    return r["name"]

        # Prendi il primo risultato simile (ordine IGDB per rilevanza),
        # dopo aver filtrato DLC/espansioni con il category filter
        for r in candidates:
            if _names_similar(query, r["name"]):
                logger.info("IGDB: '%s' → '%s'", name, r["name"])
                return r["name"]

        logger.debug("IGDB: nessun risultato simile a '%s'", name)
        return None

    except requests.RequestException as e:
        logger.warning("IGDB non raggiungibile: %s", e)
        return None
    except Exception as e:
        logger.debug("Errore IGDB: %s", e)
        return None


def _names_similar(a: str, b: str) -> bool:
    """
    Confronto flessibile tra nome candidato e risultato IGDB.
    Accetta se le parole chiave del candidato sono quasi tutte presenti nel risultato.
    Es: "club25" vs "FC 25" → False; "rocket league" vs "Rocket League" → True
    """
    a_words = set(_normalize(a).split())
    b_words = set(_normalize(b).split())
    if not a_words:
        return False
    overlap = a_words & b_words
    # Almeno il 60% delle parole del candidato devono matchare
    return len(overlap) / len(a_words) >= 0.6


def _normalize(s: str) -> str:
    import re
    return re.sub(r"[^a-z0-9 ]", " ", s.lower()).strip()


def _split_camel(s: str) -> str:
    """Separa CamelCase e numeri: 'RocketLeague' → 'Rocket League', 'FC24' → 'FC 24'."""
    import re
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)       # camelCase → camel Case
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s) # HTMLParser → HTML Parser
    s = re.sub(r"([a-zA-Z])(\d)", r"\1 \2", s)        # FC24 → FC 24
    s = re.sub(r"(\d)([a-zA-Z])", r"\1 \2", s)        # 2020Tokyo → 2020 Tokyo
    return s


# ---------------------------------------------------------------------------
# IGDB poster download
# ---------------------------------------------------------------------------

def download_game_poster(game_name: str, game_folder: Path, config: dict) -> bool:
    """
    Scarica il poster del gioco da IGDB e lo salva come poster.jpg nella cartella del gioco.
    Copia lo stesso poster in tutte le sottocartelle Season *.
    Salta silenziosamente se IGDB non è configurato o il poster esiste già.
    Ritorna True se il poster è disponibile (scaricato o già esistente).
    """
    poster_path = game_folder / "poster.jpg"
    if poster_path.exists():
        return True

    igdb_cfg = config.get("igdb", {})
    client_id = igdb_cfg.get("client_id", "")
    client_secret = igdb_cfg.get("client_secret", "")
    if not client_id or not client_secret:
        return False

    try:
        token = _get_igdb_token(client_id, client_secret)
        resp = requests.post(
            "https://api.igdb.com/v4/games",
            headers={
                "Client-ID": client_id,
                "Authorization": f"Bearer {token}",
            },
            data=f'search "{game_name}"; fields name,cover.image_id;',
            timeout=10,
        )
        resp.raise_for_status()
        results = resp.json()

        if not results:
            logger.warning("Nessuna cover trovata su IGDB per '%s'", game_name)
            return False

        # Preferisci match esatto, poi il più corto con cover
        name_lower = game_name.lower().strip()
        best = None
        for r in results:
            if r.get("cover") and r["name"].lower().strip() == name_lower:
                best = r
                break
        if best is None:
            candidates = [r for r in results if r.get("cover")]
            best = min(candidates, key=lambda r: len(r["name"])) if candidates else None

        if best is None:
            logger.warning("Nessuna cover trovata su IGDB per '%s'", game_name)
            return False

        image_id = best["cover"]["image_id"]
        # t_cover_big_2x = 528x748, buona qualità per Jellyfin
        url = f"https://images.igdb.com/igdb/image/upload/t_cover_big_2x/{image_id}.jpg"

        img_resp = requests.get(url, timeout=20)
        img_resp.raise_for_status()

        poster_path.write_bytes(img_resp.content)
        logger.info("Poster scaricato: %s (%d KB)", game_name, len(img_resp.content) // 1024)

        # Copia nelle stagioni esistenti
        for season_dir in sorted(game_folder.glob("Season *")):
            season_poster = season_dir / "poster.jpg"
            if not season_poster.exists():
                shutil.copy2(poster_path, season_poster)
                logger.debug("Poster copiato in: %s", season_dir.name)

        return True

    except requests.RequestException as e:
        logger.warning("Errore download poster '%s': %s", game_name, e)
        return False
    except Exception as e:
        logger.debug("Errore inatteso poster '%s': %s", game_name, e)
        return False


# ---------------------------------------------------------------------------
# Vision fallback
# ---------------------------------------------------------------------------

_VISION_PROMPT = (
    "What video game is shown in this screenshot? "
    "Reply with only the exact game name, nothing else. "
    "If uncertain, reply 'Unknown'."
)


def _to_base64(image_path: Path, max_side: int) -> str:
    with Image.open(image_path) as img:
        img = img.convert("RGB")
        w, h = img.size
        if max(w, h) > max_side:
            scale = max_side / max(w, h)
            img = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        return base64.b64encode(buf.getvalue()).decode()


def detect_game(frame_paths: list[Path], config: dict, keep_loaded: bool = True) -> str | None:
    """
    Identifica il gioco da 1-3 frame campionati (primo, centrale, ultimo).
    keep_loaded=True  → mantieni il modello in RAM dopo l'uso (default: run multi-clip).
    keep_loaded=False → scarica il modello dopo l'ultimo frame (ultima clip della run).
    Ritorna il nome del gioco o None se non rilevato.
    """
    if not frame_paths:
        return None

    base_url = config["ollama"]["base_url"]
    model = config["models"]["vision"]
    timeout = config["ollama"]["timeout"]
    max_side = config["processing"].get("frame_resize", 672)

    n = len(frame_paths)
    indices = sorted(set([0, n // 2, n - 1]))
    sample = [frame_paths[i] for i in indices]

    votes: list[str] = []
    url = f"{base_url.rstrip('/')}/api/generate"

    for i, frame in enumerate(sample):
        is_last = i == len(sample) - 1
        # Scarica dalla RAM solo sull'ultimo frame dell'ultima clip della run
        unload = is_last and not keep_loaded
        try:
            payload = {
                "model": model,
                "prompt": _VISION_PROMPT,
                "images": [_to_base64(frame, max_side)],
                "stream": False,
                "keep_alive": 0 if unload else "5m",
                "options": {"temperature": 0.1, "num_predict": 20},
            }
            resp = requests.post(url, json=payload, timeout=timeout)
            resp.raise_for_status()
            name = resp.json().get("response", "").strip()
            if name and name.lower() not in ("unknown", ""):
                votes.append(name)
                logger.debug("Frame %d → '%s'", i + 1, name)
        except Exception as e:
            logger.debug("Errore analisi frame %d: %s", i + 1, e)

    if not votes:
        return None

    candidate = max(set(votes), key=votes.count)
    if config.get("igdb") and not validate_game_igdb(candidate, config):
        logger.debug("Vision candidate '%s' non riconosciuto da IGDB", candidate)
    logger.info("Gioco rilevato da vision: %s", candidate)
    return candidate


def unload_vision_model(config: dict) -> None:
    """Scarica il modello vision dalla RAM di Ollama (keep_alive=0 senza immagini)."""
    try:
        base_url = config["ollama"]["base_url"]
        model = config["models"].get("vision")
        if not model:
            return
        requests.post(
            f"{base_url.rstrip('/')}/api/generate",
            json={"model": model, "prompt": "", "keep_alive": 0},
            timeout=10,
        )
        logger.debug("Modello vision scaricato dalla RAM")
    except Exception:
        pass
