"""Photos on free Hugging Face ZeroGPU Spaces.

- New photos: Z-Image Turbo (text -> image).
- Edits: FLUX.1 Kontext (previous image + instruction -> same photo with only that change).
"""

import logging
import shutil
import subprocess
import tempfile
import threading
from datetime import datetime
from pathlib import Path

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


def generate(cfg: Config, prompt: str, resolution: str, name_hint: str) -> Path:
    """New photo. Blocking call (run it in a thread). Returns the saved image path."""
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


def edit(cfg: Config, source: Path, instruction: str, resolution: str, name_hint: str) -> Path:
    """Change only what the instruction says, keep the rest of the photo. Blocking call."""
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
