# Content Generator: notes for Claude

A Telegram bot that makes AI photos and captions (with hashtags) for Instagram, YouTube and Telegram.
The full user-facing description, setup steps and file table are in `README.md`. Read it first.

## How it fits together

- `main.py` starts the aiogram bot and the background workers in one process: 1 video worker (the GPU makes one video at a time) and `PHOTO_WORKERS` (2) for photos and edits, on separate Redis lists (`app/jobs.py`).
- The bot talks with the user through Gemini (`app/assistant.py`). It creates nothing until the user confirms. Order: Gemini for the first `GEMINI_RPM_BUDGET` (12) requests in any 60 s (free tier: 15 RPM, 250K TPM), then the Ollama cloud model `OLLAMA_CLOUD_MODEL` (also when Gemini fails), then local Ollama `gemma3:4b`. The counter is in memory, so it assumes one bot process.
- Jobs go through a Redis queue (`app/jobs.py`), and `app/worker.py` processes them:
  - new photos: Z-Image Turbo on a Hugging Face ZeroGPU Space
  - edits: FLUX.1 Kontext, always applied to the latest version of the same photo
  - backup photos: Cloudflare Workers AI (FLUX.1 schnell), used only when Hugging Face fails
  - photo-to-video: Wan 2.2 (`app/video_gen.py`), with an FFmpeg zoom as the backup
- Redis also stores each chat's state: conversation (2 days), saved preferences (180 days), last post (7 days).
- All settings come from `.env` via `app/config.py`. Space names and models can be overridden there.

## Environment

- The project was developed on macOS, but **this machine is Windows**. Use `.venv\Scripts\python.exe`, not `.venv/bin/python`.
- Run: `.venv\Scripts\python.exe main.py`. This needs Redis running, Ollama for the fallback, and `.env` with `TELEGRAM_BOT_TOKEN`.
- `.env` holds secrets. Never read it aloud, print it or commit it. (On 19 Dec 2026 there was no `.env` on this machine yet.)
- `outputs/` holds generated images and is gitignored.

## Working rules

- Keep README.md in step with features: update its feature list, project-structure table and roadmap when something changes.
- Everything uses free tiers (Gemini free tier, HF ZeroGPU quota, Cloudflare ~100 images/day). Prefer free options and keep the fallbacks working.
- FLUX.1 Kontext dev is non-commercial only. Flag licenses before suggesting commercial use.

## Local GPU setup (21 Dec 2026)

- RTX 5060 Ti 16 GB, i5-12400F, 64 GB RAM. ComfyUI v0.49.0 portable in `C:\AI\ComfyUI_windows_portable` (port 8188, with ComfyUI-GGUF and the built-in Manager), models in its `models` folder. Ollama 0.40.25 in `C:\AI\Ollama`, models in `C:\AI\ollama-models`.
- Speed test (`C:\AI\benchmark\bench.py`, results in `results.md`), models already loaded:
  - photo 1024×1024 (Z-Image Turbo, 8 steps): 10.8 s; 864×1536: 13.9 s; first run with loading: 19.2 s
  - edit (FLUX.1 Kontext FP8, 20 steps): about 58 s
  - video 480×832, 81 frames = 5 s at 16 fps (Wan 2.2 I2V 14B Q5_K_M, 4+4 Lightning steps): about 350 s (400 s with loading); NVENC MP4 encode under 1 s
  - peak VRAM 13.4–15.7 GB of 16.3 for every model, so only one GPU job at a time, and Ollama must not hold VRAM during jobs
- Faster video test (23 Dec 2026, `C:\AI\benchmark\bench_fast.py`, results in `results_fast.md`), 3 s at 480x832, first run with loading: 14B GGUF Q5 211 s, **14B FP8 130 s (same quality, now used by the bot)**, 5B fp16 480x864 110 s (less motion), 5B at 704x1280 281 s. Ollama now runs on the CPU (`num_gpu: 0`): loaded on the GPU during a video it pushed Wan out of VRAM (one step took 44 min).
- Videos are connected (22 Dec 2026): `app/comfy.py` runs Wan 2.2 on ComfyUI first when it answers on `COMFY_URL` (default http://127.0.0.1:8188, checked every 30 s), then the HF Space, then the FFmpeg zoom. `start.bat` starts ComfyUI minimized. Ollama's model is unloaded before each GPU job. Photos and edits still use the online services.
- Storyboard videos (24 Dec 2026): New post -> Video -> size starts a project (`app/project*.py`): one description, a length of 3-30 s, `split_duration` into 3-5 s clips, one keyframe per shot (online photo services) to approve, then one video-line job per clip, each from its own keyframe (never the previous clip's last frame). States draft -> storyboard_ready -> generating <-> paused -> editing, review -> done / cancelled. Buttons carry the project's `ver`, clip jobs its `run`; Stop interrupts ComfyUI (`comfy.run(stop=...)`). Files: `outputs/projects/<id>/keyframeNN_vK.png`, `clipNN_vK.mp4`. Uploaded photos (Make a video), the ✅ button under a Reel photo and typed video requests (assistant action "storyboard") start a project too; a given photo becomes shot 1's frame (`first_frame`). Frames are drawn on the GPU (Z-Image, Kontext for edits) first, online services as backup. The old single-clip action "video" is only for fixing an old single-clip video.
- HunyuanVideo 1.5 test (24 Dec 2026, `C:\AI\benchmark\bench_hunyuan15.py`, results in `results_hunyuan15.md`, videos in `hunyuan15\`): 480p I2V step-distilled FP8, tiger photo 848x480, 3 s: 8 steps 144 s (168 s with loading), 12 steps 199 s; Wan 2.2 FP8 same test 141 s. Not faster, more motion but the subject drifted (bigger, purple eyes); Wan kept the photo truer. Not used by the bot; files (~21.5 GB) are in ComfyUI's models.
- Installed but not used by the bot: HunyuanVideo-Foley sound effects (ComfyUI add-on `ComfyUI-HunyuanVideo-Foley`, FP8 models in `models\foley`, test `C:\AI\benchmark\bench_foley.py`: 5 s clip in 67.5 s with models loaded, 169 s with loading, peak 7.9 GB VRAM). License: Tencent Hunyuan Community (not EU/UK/South Korea).

## Status (19 Dec 2026)

- Done: Redis queue, AI photos, captions, photo edits, Gemini conversation with saved preferences, photo-to-video.
- Not verified on this Windows machine yet: photo-to-video (added in the last commit on 18 Dec).
- Next on the roadmap: Lightning AI fast lane, Kaggle batch lane, personal Flux LoRA, voice-over and subtitles, talking avatar.
- Chat history from before 18 Dec 2026 22:29 was lost when the `.claude` folder was wiped. Keep important context in this file.
