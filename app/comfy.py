"""The local GPU: ComfyUI on this PC (RTX 5060 Ti 16 GB) makes the videos.

The workflow is the one measured in C:\\AI\\benchmark (see CLAUDE.md): Wan 2.2 14B FP8 takes about 2 min for
a 3 s video. It needs most of the 16 GB, so the worker runs one job at a time (it is a
single loop), and Ollama's model is unloaded from VRAM before each job. When ComfyUI isn't running, the
video falls back to the online Space, then to an FFmpeg zoom.
"""

import logging
import math
import random
import time
from pathlib import Path

import httpx

from app.config import Config

log = logging.getLogger(__name__)

_checked_at = 0.0
_up = False


class ComfyError(Exception):
    pass


def available(cfg: Config) -> bool:
    """Is ComfyUI running? (Checked at most every 30 s.)"""
    global _checked_at, _up
    if not cfg.comfy_url:
        return False
    if time.monotonic() - _checked_at > 30:
        try:
            _up = httpx.get(f"{cfg.comfy_url}/system_stats", timeout=2).status_code == 200
        except httpx.HTTPError:
            _up = False
        _checked_at = time.monotonic()
    return _up


def _free_vram_from_ollama(cfg: Config) -> None:
    """Ollama keeps its chat model in VRAM; the video model needs it all."""
    try:
        httpx.post(f"{cfg.ollama_url}/api/generate", json={"model": cfg.ollama_model, "keep_alive": 0}, timeout=20)
    except httpx.HTTPError:
        pass


def upload(cfg: Config, path: Path) -> str:
    """Put a file into ComfyUI's input folder; returns the name its Load nodes need."""
    with path.open("rb") as f:
        resp = httpx.post(f"{cfg.comfy_url}/upload/image", files={"image": (path.name, f)},
                          data={"overwrite": "true"}, timeout=60)
    resp.raise_for_status()
    return resp.json()["name"]


def run(cfg: Config, workflow: dict, dest_dir: Path, timeout: float) -> list[Path]:
    """Run a workflow and download its output files into dest_dir."""
    global _up
    _free_vram_from_ollama(cfg)
    resp = httpx.post(f"{cfg.comfy_url}/prompt", json={"prompt": workflow}, timeout=30)
    if resp.status_code != 200:
        raise ComfyError(f"ComfyUI refused the workflow: {resp.text[:500]}")
    prompt_id = resp.json()["prompt_id"]
    deadline = time.monotonic() + timeout
    while True:
        try:
            entry = httpx.get(f"{cfg.comfy_url}/history/{prompt_id}", timeout=10).json().get(prompt_id)
        except httpx.HTTPError as exc:
            _up = False
            raise ComfyError(f"ComfyUI stopped answering: {exc}") from exc
        if entry and entry.get("status", {}).get("completed") is not None:
            break
        if time.monotonic() > deadline:
            httpx.post(f"{cfg.comfy_url}/interrupt", timeout=10)
            raise ComfyError(f"ComfyUI took longer than {timeout:.0f} s")
        time.sleep(1)
    status = entry["status"]
    if status.get("status_str") != "success":
        raise ComfyError(f"ComfyUI failed: {str(status.get('messages'))[:800]}")
    files = []
    for output in entry["outputs"].values():
        for items in output.values():
            for item in items if isinstance(items, list) else []:
                if isinstance(item, dict) and item.get("filename") and item.get("type") == "output":
                    data = httpx.get(f"{cfg.comfy_url}/view", params={
                        "filename": item["filename"], "subfolder": item.get("subfolder", ""), "type": "output"},
                        timeout=120).content
                    path = dest_dir / item["filename"]
                    path.write_bytes(data)
                    files.append(path)
    if not files:
        raise ComfyError("ComfyUI finished but returned no file")
    return files


def video_size(width: int, height: int) -> tuple[int, int]:
    """Wan runs at about 480p (480x832 for 9:16, as measured); keep the photo's shape, multiples of 16."""
    scale = math.sqrt(480 * 832 / (width * height))
    return max(16, round(width * scale / 16) * 16), max(16, round(height * scale / 16) * 16)


def video(image_name: str, prompt: str, width: int, height: int, seconds: float, prefix: str) -> dict:
    """Wan 2.2 image-to-video 14B (FP8) with the 4+4 step Lightning LoRAs, 16 fps. FP8 uses the card's FP8
    hardware: a 3 s video took 130 s instead of 211 s with the GGUF Q5 version, same quality
    (C:\\AI\\benchmark\\results_fast.md)."""
    frames = int(round(seconds * 16)) // 4 * 4 + 1  # Wan needs 4n+1 frames: 5 s -> 81
    neg = ("blurry, low quality, distorted, static, watermark, text, extra hands, extra fingers, "
           "morphing, deforming, melting, shape changing, flapping wings, bending metal, objects merging")
    ks = {"steps": 8, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple",
          "noise_seed": random.randint(1, 2**31)}
    return {
        "1": {"class_type": "UNETLoader", "inputs": {
            "unet_name": "wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors", "weight_dtype": "default"}},
        "2": {"class_type": "UNETLoader", "inputs": {
            "unet_name": "wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors", "weight_dtype": "default"}},
        "3": {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": ["1", 0], "lora_name": "wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors", "strength_model": 1.0}},
        "4": {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": ["2", 0], "lora_name": "wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors", "strength_model": 1.0}},
        "5": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["3", 0], "shift": 5.0}},
        "6": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["4", 0], "shift": 5.0}},
        "7": {"class_type": "CLIPLoader", "inputs": {"clip_name": "umt5_xxl_fp8_e4m3fn_scaled.safetensors", "type": "wan", "device": "default"}},
        "8": {"class_type": "VAELoader", "inputs": {"vae_name": "wan_2.1_vae.safetensors"}},
        "9": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "10": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["7", 0]}},
        "11": {"class_type": "CLIPTextEncode", "inputs": {"text": neg, "clip": ["7", 0]}},
        "12": {"class_type": "WanImageToVideo", "inputs": {
            "positive": ["10", 0], "negative": ["11", 0], "vae": ["8", 0], "width": width, "height": height,
            "length": frames, "batch_size": 1, "start_image": ["9", 0]}},
        "13": {"class_type": "KSamplerAdvanced", "inputs": {
            "model": ["5", 0], "add_noise": "enable", **ks, "positive": ["12", 0], "negative": ["12", 1],
            "latent_image": ["12", 2], "start_at_step": 0, "end_at_step": 4, "return_with_leftover_noise": "enable"}},
        "14": {"class_type": "KSamplerAdvanced", "inputs": {
            "model": ["6", 0], "add_noise": "disable", **ks, "positive": ["12", 0], "negative": ["12", 1],
            "latent_image": ["13", 0], "start_at_step": 4, "end_at_step": 10000, "return_with_leftover_noise": "disable"}},
        "15": {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["8", 0]}},
        "16": {"class_type": "CreateVideo", "inputs": {"images": ["15", 0], "fps": 16.0}},
        "17": {"class_type": "SaveVideo", "inputs": {
            "video": ["16", 0], "filename_prefix": f"bot/{prefix}", "format": "mp4", "codec": "h264"}},
    }
