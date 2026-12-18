# Content Generator

A Telegram bot that creates photos and captions for **Instagram, YouTube and Telegram**, built on free tools.
You tell it what you'd like to post, in any language. Instead of generating something from the first message, the bot **talks with you** (powered by Google Gemini): it asks a few short questions, shows the choices so far, asks about any other preferences, and creates the post (an AI photo in the right size plus a ready-to-post caption with hashtags) only after you confirm.
Then you write what to change, and it edits **that same photo** instead of making a new one.

## Features

- **Talks first, creates after you confirm:** [Gemini](https://ai.google.dev) asks one question at a time (platform, what's in the photo, style, mood, caption tone…), never what you already said, with tap-to-answer buttons; you can also type anything. When it knows enough, it asks you to confirm before anything is generated.
- **Your choices are shown and remembered:** every question shows a 📋 list of what you've chosen so far. Before confirming, the bot asks about any other preferences (colors, things to avoid, emojis, caption language…).
- **Saved preferences:** your lasting choices (platform, style, caption tone and language, things to avoid) are saved when a post is created. Each conversation starts fresh after a post; say «use my preferences» (or «same as before») to apply them instead of answering everything again. `/preferences` shows them, with a button to forget them.
- **AI photos:** made by [Z-Image Turbo](https://huggingface.co/spaces/Tongyi-MAI/Z-Image-Turbo) on a free Hugging Face ZeroGPU Space.
- **Edits that keep the photo:** [FLUX.1 Kontext](https://huggingface.co/spaces/black-forest-labs/FLUX.1-Kontext-Dev) changes only what you ask, e.g. "make the cup red" or "remove the girl". Each edit builds on the latest version. Caption changes are rewritten by Gemini.
- **Captions and hashtags** in your language, styled for each platform.
- **Local fallback:** without a Gemini key, or when Gemini is unreachable or its free daily limit is reached, the local AI ([Ollama](https://ollama.com) with `gemma3:4b`) holds the same conversation, less well.
- **Job queue:** Redis keeps requests in line, and the bot shows status updates while it works.
- **Full quality on request:** photos are sent compressed. Write "send full quality" to get the original file.
- **Commands:** `/new` starts over, `/preferences` shows saved preferences, `/help` explains the bot.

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
                    ├─ Gemini: the conversation,         ├─ Z-Image Turbo (HF ZeroGPU): new photos
                    │  image prompt, caption, edits      ├─ FLUX.1 Kontext (HF ZeroGPU): photo edits
                    └─ Ollama (local): fallback          └─ FFmpeg: exact size, PNG
```

Redis also keeps each chat's conversation (2 days), the choices for the post being discussed, saved preferences (180 days) and the last post (7 days), so follow-up messages can refer to it.

## Example

```
You:  I want a post about coffee
Bot:  Nice! Where will you post it?                [Instagram] [YouTube] [Telegram]
You:  (taps Instagram)
Bot:  What should the photo show?                  [Latte art] [Coffee beans] [Café]
      📋
      • Format: Instagram post
You:  latte art by a rainy window
Bot:  Any other preferences? Colors, emojis…       [No, that's all] …
      📋
      • Format: Instagram post
      • Photo: latte art by a rainy window
…
Bot:  Shall I create it?                           [✅ Create] [✏️ Change something]
You:  (taps ✅ Create)  →  the photo and the caption
You:  сделай чашку красной    →  only the cup changes
You:  send full quality       →  the original PNG file
```

## Requirements

- macOS (developed on an M1 MacBook Air with 8 GB RAM); other systems should work with small changes
- Python 3.13
- [Homebrew](https://brew.sh), [Redis](https://redis.io), [FFmpeg](https://ffmpeg.org)
- [Ollama](https://ollama.com) with the `gemma3:4b` model (~3.4 GB)
- A Telegram bot token from [@BotFather](https://t.me/BotFather)
- A free Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey) (optional, but the conversation is much better with it)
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
GEMINI_API_KEY=your-gemini-key

# Optional
ALLOWED_USER_IDS=            # comma-separated Telegram user IDs; empty = anyone can use the bot
GEMINI_MODEL=gemini-3.1-flash-lite
CLOUDFLARE_ACCOUNT_ID=       # backup image generator, used when Hugging Face fails
CLOUDFLARE_API_TOKEN=        # token with the Workers AI permission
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
| `app/bot.py` | Telegram messages, buttons, the 📋 choices list, commands |
| `app/assistant.py` | The conversation: Gemini, with the local AI as a fallback |
| `app/conversation.py` | Each chat's conversation, current choices and saved preferences |
| `app/captions.py` | Ollama: image prompts and captions when the assistant didn't write them; model warm-up |
| `app/image_gen.py` | Z-Image Turbo (new photos) and FLUX.1 Kontext (edits); FLUX.1 schnell on Cloudflare as the backup |
| `app/worker.py` | Processes queued jobs: new posts and edits |
| `app/jobs.py` | Redis job queue |
| `app/memory.py` | Remembers each chat's last post |

## Limitations

- **Gemini free tier:** limited requests per day (reset at midnight Pacific time); each message to the bot is one request. On the free tier, Google may use the content to improve its products. When the limit is reached, the local AI takes over until the reset.
- **Small local AI (fallback):** `gemma3:4b` fits in 8 GB of RAM but holds the conversation much less well than Gemini, and its Uzbek is weak.
- **Free GPU quota:** Hugging Face ZeroGPU has daily limits. Edits use more quota than new photos. With Cloudflare set up, photos switch to it automatically (about 100 free a day, reset at 00:00 UTC). Cloudflare can't edit photos, so an edit there makes a new photo with the change.
- **Speed:** new photos take ~20–60 s and edits ~30–90 s; each reply in the conversation takes a few seconds.
- **Runs on your computer:** the bot only works while `main.py` is running and the computer is online.
- **Licenses:** FLUX.1 Kontext dev is for **non-commercial use only**. Check each model's license before any commercial use.

## Roadmap

- [x] Telegram bot with a Redis queue
- [x] AI photos (Z-Image Turbo) and captions (Ollama)
- [x] Photo edits that keep the photo (FLUX.1 Kontext)
- [x] Gemini conversation that asks before creating, with saved preferences
- [ ] Lightning AI as a fast lane (models kept on disk, warm worker)
- [ ] Kaggle as a batch lane for heavy jobs
- [ ] Personal Flux LoRA (your face or brand style)
- [ ] Voice-over (F5-TTS / XTTS) and subtitles (Whisper)
- [x] Reels and Shorts videos from the photo (Wan 2.2, with an FFmpeg zoom as the backup)
- [ ] Talking avatar from a photo (LivePortrait)
