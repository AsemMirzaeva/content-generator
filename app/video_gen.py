"""Turns a post's photo into a short video.

- Main: Wan 2.2 image-to-video on this PC's GPU (ComfyUI, app/comfy.py): ~3.5 min for 3 s, ~6 min for 5 s.
- Next (ComfyUI not running or failing): Wan 2.2 on a free Hugging Face ZeroGPU Space: things in the photo really move
  (about 3.5 s, made in ~45 s, upscaled here to the post's size).
- Backup (Space down or GPU quota used up): FFmpeg makes a slow zoom over the photo, so a video always arrives.
"""

import logging
import subprocess
import tempfile
import threading
from pathlib import Path

from gradio_client import handle_file

from app import comfy
from app.config import Config
from app.image_gen import _client

log = logging.getLogger(__name__)

SECONDS = 3.5  # default; the Space allows 0.5-5 s, and longer takes more of the free GPU quota
FPS = 30


def size(resolution: str) -> tuple[str, str]:
    w, h = resolution.split(" ")[0].split("x")
    return w, h


def animate(cfg: Config, image: Path, motion: str, resolution: str, seconds: float = SECONDS,
            dest: Path | None = None, stop: threading.Event | None = None) -> tuple[Path, bool]:
    """Make an MP4 (next to the photo unless dest is given), exactly `seconds` long. Returns (path, ai) where
    ai=False means the zoom backup was used. If `stop` is set during the local GPU step, comfy.Stopped is raised
    (no backup is tried)."""
    exact = dest is not None  # a storyboard clip: the zoom backup must be exactly as long too
    dest = dest or image.with_suffix(".mp4")
    if comfy.available(cfg):
        try:
            _animate_local(cfg, image, motion, resolution, dest, seconds, stop)
            return dest, True
        except comfy.Stopped:
            raise
        except Exception as exc:
            log.warning("Local GPU video failed, trying the online Space: %r", exc)
    if stop is not None and stop.is_set():
        raise comfy.Stopped
    try:
        _animate_hf(cfg, image, motion, resolution, dest, seconds)
        return dest, True
    except Exception as exc:
        log.warning("AI video failed, making a zoom video instead: %r", exc)
    _zoom(image, resolution, dest, seconds, exact)
    return dest, False


def _animate_local(cfg: Config, image: Path, motion: str, resolution: str, dest: Path, seconds: float,
                   stop: threading.Event | None = None) -> None:
    """Wan 2.2 on this PC's GPU, made at ~480p and upscaled to the post's size."""
    prompt = f"{motion}. Smooth, natural motion, stable camera, high quality animation."
    log.info("Video prompt (local GPU): %s", prompt)
    w, h = (int(x) for x in size(resolution))
    vw, vh = comfy.video_size(w, h)
    name = comfy.upload(cfg, image)
    with tempfile.TemporaryDirectory() as tmp:
        src = comfy.run(cfg, comfy.video(name, prompt, vw, vh, min(max(seconds, 1.0), 5.0), image.stem),
                        Path(tmp), timeout=1500, stop=stop)[0]
        vf = f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h},fps={FPS}"
        # Wan makes seconds x 16 + 1 frames (its 4n+1 rule); the extra frame is cut so clips join exactly.
        _ffmpeg(["-i", str(src), "-vf", vf, "-t", f"{seconds:g}"], dest)


def _animate_hf(cfg: Config, image: Path, motion: str, resolution: str, dest: Path, seconds: float) -> None:
    prompt = f"{motion}. Smooth, natural motion, stable camera, high quality animation."
    log.info("Video prompt: %s", prompt)
    video, _seed = _client(cfg, cfg.video_space).predict(
        input_image=handle_file(str(image)), prompt=prompt, steps=6, duration_seconds=min(max(seconds, 0.5), 5.0),
        randomize_seed=True, api_name="/generate_video",
    )
    src = video["video"] if isinstance(video, dict) else video
    w, h = size(resolution)
    # Upscale to the post's size and re-encode so every phone plays it (H.264, yuv420p, fast start).
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h},fps={FPS}"
    _ffmpeg(["-i", str(src), "-vf", vf, "-t", f"{seconds:g}"], dest)


def _zoom(image: Path, resolution: str, dest: Path, seconds: float = SECONDS, exact: bool = False) -> None:
    w, h = size(resolution)
    # A bit longer (the zoom has no other motion to look at), except for a storyboard clip.
    frames = int(seconds * FPS) + (0 if exact else 30)
    # Scale up first so the slow zoom doesn't jitter, then zoom 1.0 -> 1.15 toward the center.
    vf = (f"scale={int(w) * 4}:-2,zoompan=z='1+0.15*on/{frames}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
          f":d={frames}:s={w}x{h}:fps={FPS}")
    _ffmpeg(["-loop", "1", "-i", str(image), "-vf", vf, "-frames:v", str(frames)], dest)


def _ffmpeg(args: list[str], dest: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", *args, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20",
         "-movflags", "+faststart", "-an", str(dest)],
        check=True,
    )
