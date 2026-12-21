"""Photos on free Hugging Face ZeroGPU Spaces, with Cloudflare Workers AI as the backup.

- New photos: Z-Image Turbo (text -> image).
- Edits: FLUX.1 Kontext (previous image + instruction -> same photo with only that change).
- Backup (when Hugging Face fails, e.g. its free GPU quota is used up): FLUX.1 schnell on Cloudflare,
  free up to 10,000 "neurons" a day (~100 photos). It can't edit, so an edit becomes a new photo
  made from the old description plus the change.
"""

import logging
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import base64

import httpx
from gradio_client import Client, handle_file

from app.config import Config

log = logging.getLogger(__name__)

_clients: dict[str, Client] = {}
_lock = threading.Lock()


def _client(cfg: Config, space: str) -> Client:
    with _lock:
        if space not in _clients:
            _clients[space] = Client(space, token=cfg.hf_token, verbose=False)
        return _clients[space]


def _new_path(cfg: Config, name_hint: str, seed) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return cfg.output_dir / f"{stamp}_{name_hint}_{int(float(seed))}.png"


def _fit_png(src: Path, dest: Path, size: str) -> None:
    """Convert any image to PNG at exactly WxH (scale to cover, then center-crop)."""
    w, h = size.split("x")
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-vf", vf, "-frames:v", "1", str(dest)],
        check=True,
    )


def image_size(src: Path) -> tuple[int, int]:
    """Width and height of an image file."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                          "-of", "csv=p=0", str(src)], capture_output=True, text=True, check=True).stdout
    w, h = out.strip().split(",")[:2]
    return int(w), int(h)


def prepare_upload(cfg: Config, src: Path, resolution: str, name_hint: str) -> Path:
    """A photo the user sent, as a PNG in the format's exact size (center-cropped), ready to edit or animate."""
    dest = _new_path(cfg, f"{name_hint}_upload", 0)
    _fit_png(src, dest, resolution.split(" ")[0])
    return dest


CLOUDFLARE_URL ="https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/@cf/black-forest-labs/flux-1-schnell"
HF_PAUSE_SECONDS = 3600  # after a quota error, go straight to the backup for a while
_hf_paused_until = 0.0


class GenerationError(Exception):
    pass


def _use_hf(cfg: Config) -> bool:
    return not (cfg.cloudflare_ready and time.monotonic() < _hf_paused_until)


def _hf_failed(cfg: Config, exc: Exception) -> None:
    """Re-raise if there's no backup; otherwise log it (and pause Hugging Face if its quota is gone)."""
    global _hf_paused_until
    if not cfg.cloudflare_ready:
        raise exc
    text = str(exc).lower()
    if "quota" in text or "zerogpu" in text:
        _hf_paused_until = time.monotonic() + HF_PAUSE_SECONDS
        log.warning("Hugging Face quota used up: using Cloudflare for the next %s min", HF_PAUSE_SECONDS // 60)
    else:
        log.warning("Hugging Face failed, using Cloudflare for this photo: %s", exc)


def _cloudflare(cfg: Config, prompt: str, resolution: str, name_hint: str) -> Path:
    """FLUX.1 schnell makes square 1024x1024 JPEGs; it's cropped to the format's size."""
    size = resolution.split(" ")[0]
    w, h = (int(x) for x in size.split("x"))
    if w != h:
        prompt = prompt.rstrip(". ") + ". The main subject is in the center of the frame."
    resp = httpx.post(
        CLOUDFLARE_URL.format(account=cfg.cloudflare_account_id),
        headers={"Authorization": f"Bearer {cfg.cloudflare_api_token}"},
        json={"prompt": prompt[:2048], "steps": 8},
        timeout=120,
    )
    if resp.status_code != 200:
        raise GenerationError(f"Cloudflare HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    dest = _new_path(cfg, f"{name_hint}_cf", time.time())
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / "cf.jpg"
        raw.write_bytes(base64.b64decode(data["result"]["image"]))
        _fit_png(raw, dest, size)
    log.info("Image saved (Cloudflare): %s", dest)
    return dest


def generate(cfg: Config, prompt: str, resolution: str, name_hint: str) -> Path:
    """New photo. Blocking call (run it in a thread). Returns the saved image path."""
    if _use_hf(cfg):
        try:
            return _generate_hf(cfg, prompt, resolution, name_hint)
        except Exception as exc:
            _hf_failed(cfg, exc)
    return _cloudflare(cfg, prompt, resolution, name_hint)


def _generate_hf(cfg: Config, prompt: str, resolution: str, name_hint: str) -> Path:
    images, seed, _ = _client(cfg, cfg.image_space).predict(
        prompt=prompt,
        resolution=resolution,
        steps=8,
        random_seed=True,
        api_name="/generate",
    )
    image = images[0]["image"]
    src = Path(image["path"] if isinstance(image, dict) else image)
    dest = _new_path(cfg, name_hint, seed)
    _fit_png(src, dest, resolution.split(" ")[0])
    log.info("Image saved: %s", dest)
    return dest


def edit(cfg: Config, source: Path, instruction: str, resolution: str, name_hint: str,
         description: str = "") -> tuple[Path, bool]:
    """Change only what the instruction says, keep the rest of the photo. Blocking call.

    Returns (path, remade): remade is True when the backup had to make a new photo instead of editing.
    """
    if _use_hf(cfg):
        try:
            return _edit_hf(cfg, source, instruction, resolution, name_hint), False
        except Exception as exc:
            _hf_failed(cfg, exc)
    prompt = f"{description[:1700]}\nChange from the previous version: {instruction}" if description else instruction
    return _cloudflare(cfg, prompt, resolution, f"{name_hint}_edit"), True


def _edit_hf(cfg: Config, source: Path, instruction: str, resolution: str, name_hint: str) -> Path:
    result, seed = _client(cfg, cfg.edit_space).predict(
        input_image=handle_file(str(source)),
        prompt=f"{instruction.rstrip('.')}. Keep everything else exactly the same.",
        randomize_seed=True,
        guidance_scale=2.5,
        steps=28,
        api_name="/infer",
    )
    src = Path(result["path"] if isinstance(result, dict) else result)
    dest = _new_path(cfg, f"{name_hint}_edit", seed)
    with tempfile.TemporaryDirectory() as tmp:  # the Space returns WebP at its own size
        raw = Path(tmp) / f"edit{src.suffix or '.webp'}"
        shutil.copy(src, raw)
        _fit_png(raw, dest, resolution.split(" ")[0])
    log.info("Edited image saved: %s", dest)
    return dest
