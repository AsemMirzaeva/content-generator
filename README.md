# Content Generator

A Telegram bot that creates photos and captions for **Instagram, YouTube and Telegram**, built only on free tools.
You send an idea in any language. The bot asks where you'll post it and sends back an AI photo in the right size plus a ready-to-post caption with hashtags.
Then you write what to change, and it edits **that same photo** instead of making a new one.

## Features

- **AI photos:** made by [Z-Image Turbo](https://huggingface.co/spaces/Tongyi-MAI/Z-Image-Turbo) on a free Hugging Face ZeroGPU Space.
- **Edits that keep the photo:** [FLUX.1 Kontext](https://huggingface.co/spaces/black-forest-labs/FLUX.1-Kontext-Dev) changes only what you ask, e.g. "make the cup red" or "remove the girl". Each edit builds on the latest version.
- **Captions and hashtags:** written by a local AI ([Ollama](https://ollama.com) with `gemma3:4b`) in the user's language, styled for each platform.
- **Understands follow-up messages:** the local AI decides whether a message is a new idea, a change to the last post (photo, caption or both), a request for the full-quality file, or a question about the bot.
- **A "✏️ No, edit my last post" button** for when the bot mistakes an edit for a new idea.
- **Job queue:** Redis keeps requests in line, and the bot shows status updates while it works.
- **Full quality on request:** photos are sent compressed. Write "send full quality" to get the original file.

## Formats

| Button | Size | Ratio |
|---|---|---|
| Instagram post | 1024×1024 | 1:1 |
| Instagram Reel / Story | 864×1536 | 9:16 |
| YouTube thumbnail | 1536×864 | 16:9 |
| YouTube Shorts | 864×1536 | 9:16 |
| Telegram post | 1536×864 | 16:9 |
| Telegram story | 864×1536 | 9:16 |

## How it works

```
Telegram  ──►  Bot (aiogram)  ──►  Redis queue  ──►  Worker
                    │                                   │
                    │ understands follow-up messages    ├─ Ollama (local): image prompt + caption
                    └── Ollama (local)                  ├─ Z-Image Turbo (HF ZeroGPU): new photos
                                                        ├─ FLUX.1 Kontext (HF ZeroGPU): photo edits
                                                        └─ FFmpeg: exact size, PNG
```

Each chat's last post (photo, description, caption, format) is remembered in Redis for 7 days, so follow-up messages can refer to it.

## Example

1. Send: `Morning coffee in a cozy café, warm sunlight`
2. Tap **Telegram story (864×1536)**.
3. You get the photo and a caption.
4. Send: `сделай чашку красной` ("make the cup red"). Only the cup changes.
5. Send: `shorter caption please`. Only the caption changes.
6. Send: `send full quality`. You get the original PNG file.

## Requirements

- macOS (developed on an M1 MacBook Air with 8 GB RAM); other systems should work with small changes
- Python 3.13
- [Homebrew](https://brew.sh), [Redis](https://redis.io), [FFmpeg](https://ffmpeg.org)
- [Ollama](https://ollama.com) with the `gemma3:4b` model (~3.4 GB)
- A Telegram bot token from [@BotFather](https://t.me/BotFather)
- A free [Hugging Face](https://huggingface.co) account

## Setup

```bash
# 1. System tools
brew install redis ffmpeg
brew services start redis
brew install --cask ollama        # the Homebrew formula needs full Xcode to build; the app doesn't
open -a Ollama
ollama pull gemma3:4b

# 2. Python environment
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 3. Log in to Hugging Face (more free GPU quota than anonymous use)
.venv/bin/hf auth login
```

Create a `.env` file in the project folder:

```env
TELEGRAM_BOT_TOKEN=123456789:your-bot-token
HF_TOKEN=hf_your-hugging-face-token

# Optional
ALLOWED_USER_IDS=            # comma-separated Telegram user IDs; empty = anyone can use the bot
REDIS_URL=redis://localhost:6379/0
OLLAMA_URL=http://localhost:11434
OLLAMA_MODEL=gemma3:4b
IMAGE_SPACE=Tongyi-MAI/Z-Image-Turbo
EDIT_SPACE=black-forest-labs/FLUX.1-Kontext-Dev
```

> **Never commit `.env`.** It's listed in `.gitignore`.

## Run

```bash
.venv/bin/python main.py
```

The bot runs while this process runs. Generated images are saved in `outputs/`.

## Project structure

| File | Purpose |
|---|---|
| `main.py` | Starts the bot and the worker |
| `app/config.py` | Settings from `.env` |
| `app/presets.py` | The six formats and their sizes |
| `app/bot.py` | Telegram messages, buttons and routing |
| `app/captions.py` | Ollama: image prompts, captions, edits, understanding messages |
| `app/image_gen.py` | Z-Image Turbo (new photos) and FLUX.1 Kontext (edits) |
| `app/worker.py` | Processes queued jobs: new posts and edits |
| `app/jobs.py` | Redis job queue |
| `app/memory.py` | Remembers each chat's last post |

## Limitations

- **Small local AI:** `gemma3:4b` fits in 8 GB of RAM but sometimes misreads messages. Uzbek is understood less well than Russian or English.
- **Free GPU quota:** Hugging Face ZeroGPU has daily limits. Edits use more quota than new photos.
- **Speed:** new photos take ~20–60 s and edits ~30–90 s, plus a few seconds for the local AI to read each message.
- **Runs on your computer:** the bot only works while `main.py` is running and the computer is online.
- **Licenses:** FLUX.1 Kontext dev is for **non-commercial use only**. Check each model's license before any commercial use.

## Roadmap

- [x] Telegram bot with a Redis queue
- [x] AI photos (Z-Image Turbo) and captions (Ollama)
- [x] Photo edits that keep the photo (FLUX.1 Kontext)
- [ ] Lightning AI as a fast lane (models kept on disk, warm worker)
- [ ] Kaggle as a batch lane for heavy jobs
- [ ] Personal Flux LoRA (your face or brand style)
- [ ] Voice-over (F5-TTS / XTTS) and subtitles (Whisper)
- [ ] Reels and Shorts videos (Wan / LTX-Video, assembled with FFmpeg)
- [ ] Talking avatar from a photo (LivePortrait)
