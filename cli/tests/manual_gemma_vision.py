#!/usr/bin/env python3
"""
Test vision con gemma3:4b — nessun limite su input/output.
Estrae tutti i frame dalla clip e stampa la risposta completa per ogni frame.

Uso: python test_gemma_vision.py <path_clip>
"""

import base64
import io
import subprocess
import sys
import tempfile
from pathlib import Path

import requests
from PIL import Image

OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "llama3.2-vision:11b"

SYSTEM_PROMPT = (
    "Analizzi frame di clip di videogiochi in sequenza. "
    "Al primo frame identifica il gioco: usa questa informazione per interpretare correttamente UI, meccaniche e azioni nei frame successivi. "
    "Non assumere che il protagonista dell'azione sia chi ha registrato il video: analizza l'ambiente e individua chi sta svolgendo l'azione principale oggetto della clip. "
    "Per ogni frame indica in italiano: (1) azione principale e chi la compie, (2) punteggio/vita/stato se visibile, (3) collegamento ai frame precedenti. "
    "Sii conciso."
)

FRAME_PROMPT = "Frame {i}/{total}. Chi compie l'azione principale? Punteggio o stato visibile? Cosa è cambiato?"


def extract_frames(video_path: Path, out_dir: Path) -> list[Path]:
    """
    Estrae due set di frame e li unisce:
    - Contesto: 1 frame ogni 3 secondi (narrativa generale)
    - Scene change: frame nei momenti di maggior cambiamento visivo (eventi chiave)
    I frame vengono etichettati con il timestamp per dare al modello il senso del tempo.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    ctx_dir = out_dir / "ctx"
    scene_dir = out_dir / "scene"
    ctx_dir.mkdir(exist_ok=True)
    scene_dir.mkdir(exist_ok=True)

    # Frame di contesto: 1 ogni 3s
    subprocess.run([
        "ffmpeg", "-i", str(video_path),
        "-vf", "fps=1/3",
        "-q:v", "2", "-loglevel", "error",
        str(ctx_dir / "ctx_%04d.jpg"),
    ], check=True)

    # Frame di scene change (soglia 0.35 = cambiamenti significativi)
    subprocess.run([
        "ffmpeg", "-i", str(video_path),
        "-vf", "select=gt(scene\\,0.35),setpts=N/TB",
        "-vsync", "vfr",
        "-pix_fmt", "yuvj420p",
        "-q:v", "2", "-loglevel", "error",
        str(scene_dir / "scene_%04d.jpg"),
    ], check=True)

    # Ottieni la durata del video
    probe = subprocess.run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(video_path),
    ], capture_output=True, text=True)
    duration = float(probe.stdout.strip() or "0")

    ctx_frames = sorted(ctx_dir.glob("ctx_*.jpg"))
    scene_frames = sorted(scene_dir.glob("scene_*.jpg"))

    # Assegna timestamp approssimativi e costruisci lista unica
    tagged: list[tuple[float, Path, str]] = []

    for i, f in enumerate(ctx_frames):
        ts = (i + 0.5) * 3.0
        tagged.append((min(ts, duration), f, f"contesto ~{ts:.0f}s"))

    n_scene = len(scene_frames)
    for i, f in enumerate(scene_frames):
        ts = (i / max(n_scene - 1, 1)) * duration if n_scene > 1 else duration / 2
        tagged.append((ts, f, f"evento ~{ts:.1f}s"))

    # Ordina per timestamp, rimuovi frame troppo vicini (<0.8s di distanza)
    tagged.sort(key=lambda x: x[0])
    merged: list[tuple[float, Path, str]] = []
    for ts, path, label in tagged:
        if not merged or ts - merged[-1][0] >= 0.8:
            merged.append((ts, path, label))

    return merged


def frame_to_base64(path: Path) -> str:
    with Image.open(path) as img:
        img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=90)
        return base64.b64encode(buf.getvalue()).decode()


def ask_gemma_with_history(messages: list) -> tuple[str, list]:
    """Invia i messaggi al modello e ritorna (risposta, messages aggiornato)."""
    payload = {
        "model": MODEL,
        "messages": messages,
        "stream": False,
        "keep_alive": "10m",
    }
    resp = requests.post(OLLAMA_URL, json=payload, timeout=300)
    resp.raise_for_status()
    reply = resp.json().get("message", {}).get("content", "").strip()
    messages.append({"role": "assistant", "content": reply})
    return reply, messages


def main():
    if len(sys.argv) < 2:
        print("Uso: python test_gemma_vision.py <path_clip>")
        sys.exit(1)

    video_path = Path(sys.argv[1])
    if not video_path.exists():
        print(f"File non trovato: {video_path}")
        sys.exit(1)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        print(f"Estrazione frame da: {video_path.name}")
        merged = extract_frames(video_path, tmp_dir)
        total = len(merged)
        print(f"Estratti {total} frame (contesto + scene change)\n")
        print("=" * 60)

        # Conversazione con memoria: messages cresce ad ogni frame
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]

        for i, (ts, frame, label) in enumerate(merged, 1):
            print(f"\n--- FRAME {i}/{total} [{label}]: {frame.name} ---")
            image_b64 = frame_to_base64(frame)

            messages.append({
                "role": "user",
                "content": f"Frame {i}/{total} ({label}). " + FRAME_PROMPT.format(i=i, total=total),
                "images": [image_b64],
            })

            response, messages = ask_gemma_with_history(messages)
            print(response)
            print("-" * 60)

        # Riassunto finale con title + tags
        print("\n" + "=" * 60)
        print("TITLE + TAGS")
        print("=" * 60)
        messages.append({
            "role": "user",
            "content": "In base a tutti i frame: dai un titolo breve (max 8 parole) e 3-5 tag. Formato:\nTitolo: ...\nTag: ...",
        })
        summary, _ = ask_gemma_with_history(messages)
        print(summary)


if __name__ == "__main__":
    main()
