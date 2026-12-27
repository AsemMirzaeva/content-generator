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
- **Backups that stay under the free limit:** the bot counts its Gemini requests and sends at most 12 a minute (the free tier allows 15). From the 13th, or when Gemini fails, an [Ollama](https://ollama.com) cloud model (`gemma4:31b-cloud`, needs `ollama signin`) answers instead. If that isn't set up or fails too, for example with no internet, the local AI (Ollama with `gemma3:4b`) holds the same conversation, less well.
- **No lost messages on restart:** a small gateway (`gateway.py`) reads Telegram and puts every message in RabbitMQ; the bot reads them from there, so messages sent while the bot restarts wait in the queue instead of being lost.
- **Job queues:** Redis keeps requests in two lines: videos (this PC's graphics card, one at a time) and photos and edits (online services, two at a time), so a photo never waits behind a video. The bot shows status updates while it works.
- **Full quality on request:** photos are sent compressed. Write "send full quality" to get the original file.
- **Language choice:** `/start` greets the user and offers Русский, English and O'zbekcha as buttons; any other language can be typed. The bot remembers it (180 days) and the assistant always answers in it.
- **Buttons under the message box**, in one row: 🆕 New post, 🌐 Language, and 🕘 History once you've made a post. The same items, plus Preferences and Help, are in the **Menu button** next to the message box: 🆕 New post, 🕘 History, 🌐 Language, ⭐ Preferences and ❓ Help, in the user's Telegram language (English, Russian or Uzbek).
- **History:** your last 10 posts (kept 90 days). Tap one to get its photo and caption again and keep editing it or make a video. The assistant also knows your past posts, so «like the coffee post» works.
- **Commands:** `/start` welcome and language choice, `/new` starts over, `/preferences` shows saved preferences, `/language` changes the language, `/help` explains the bot.

- **Videos on this PC's graphics card:** Wan 2.2 runs in ComfyUI on the local GPU (`start.bat` starts it); the online Space is the backup when ComfyUI isn't running.
- **Questions before every photo and video:** after the topic, 10 built-in questions (style, time of day, weather, colours, mood, other people; for videos speed, camera, how much happens and the ending; for photos framing, background, lighting and space for text) take turns with up to 10 questions the AI writes about this topic (or about your photo, once the AI has looked at it). The built-in ones use no AI, so they come instantly and cover the time the AI needs to think. Tap an answer, type your own, ⏭ Skip, or ✅ Enough to start. With your own photo, ‹Keep as in my photo› is the first choice; other times of day, weather or colours change the photo before the video starts.
- **Videos, 3–30 seconds, one continuous shot from your photo:** start from New post → Video → size, from your own photo (Make a video), or just type «a 15 second video of…». The bot asks the length right after the size, then the description, then the questions (below). No frames to approve: the video starts right after the questions. Part 1 (3–4 s) is made from your photo; every next part continues from the last moment of the part before, so it plays as one smooth shot. Without a photo, the bot shows 4 real photos from Pexels to pick the start picture from (if `PEXELS_API_KEY` is set), or 🎨 the AI draws one from the description. The video in the chat grows after every part. ❌ Stop pauses (finished parts are kept): then ✏️ Edit a part, ▶️ Continue or 🗑 Cancel. At the end: 🔄 Redo a part (old versions are kept) or ✅ Finish, which sends the caption and saves the video to History. Changing a part remakes the parts after it, so the shot stays smooth.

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
Telegram  ──►  Gateway  ──►  RabbitMQ  ──►  Bot (aiogram)  ──►  Redis queue  ──►  Worker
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
- [RabbitMQ](https://www.rabbitmq.com) (on Windows: Erlang/OTP 28 and the RabbitMQ installer; it runs as a service), unless `TELEGRAM_VIA=polling`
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
GEMINI_RPM_BUDGET=12         # Gemini requests per minute; from the next one on, the Ollama cloud model answers
OLLAMA_CLOUD_MODEL=gemma4:31b-cloud   # needs `ollama signin`; leave empty to go straight to the local model
CLOUDFLARE_ACCOUNT_ID=       # backup image generator, used when Hugging Face fails
CLOUDFLARE_API_TOKEN=        # token with the Workers AI permission
PEXELS_API_KEY=              # optional: free key from pexels.com/api, real photos as video start pictures
REDIS_URL=redis://localhost:6379/0
TELEGRAM_VIA=rabbitmq        # rabbitmq: gateway.py queues Telegram updates; polling: main.py reads Telegram itself
RABBITMQ_URL=amqp://guest:guest@127.0.0.1:5672/
OLLAMA_URL=http://localhost:11434
OLLAMA_MODEL=gemma3:4b
IMAGE_SPACE=Tongyi-MAI/Z-Image-Turbo
EDIT_SPACE=black-forest-labs/FLUX.1-Kontext-Dev
```

> **Never commit `.env`.** It's listed in `.gitignore`.

## Run

```bash
.venv/bin/python gateway.py   # in its own window; skip with TELEGRAM_VIA=polling
.venv/bin/python main.py
```

On Windows, `start.bat` starts Redis, RabbitMQ, Ollama, ComfyUI, the gateway (minimized) and the bot.

The bot runs while this process runs. Generated images are saved in `outputs/`.

## Project structure

| File | Purpose |
|---|---|
| `ARCHITECTURE.md` | Full architecture: components, workflow diagrams, data, fallbacks |
| `main.py` | Starts the bot and the workers (1 for videos, 2 for photos and edits); reads Telegram updates from RabbitMQ |
| `gateway.py` | Reads Telegram updates and puts them in RabbitMQ, so none are lost while `main.py` restarts |
| `app/updates.py` | RabbitMQ: the gateway loop and reading updates into the bot |
| `app/config.py` | Settings from `.env` |
| `app/presets.py` | The six formats and their sizes |
| `app/bot.py` | Telegram messages, buttons, the 📋 choices list, commands |
| `app/assistant.py` | The conversation: Gemini, with the local AI as a fallback |
| `app/conversation.py` | Each chat's conversation, current choices and saved preferences |
| `app/captions.py` | Ollama: image prompts and captions when the assistant didn't write them; model warm-up |
| `app/comfy.py` | The local GPU: ComfyUI client and the Wan 2.2 video workflow |
| `app/image_gen.py` | Z-Image Turbo (new photos) and FLUX.1 Kontext (edits); FLUX.1 schnell on Cloudflare as the backup |
| `app/worker.py` | Processes queued jobs: new posts and edits |
| `app/project.py` | Storyboard videos: project state in Redis, length splitting, joining clips, texts |
| `app/project_worker.py` | Videos: planning the parts from the description and answers, making each part from the previous part's last frame, the video's buttons |
| `app/stock.py` | Pexels: real stock photos offered as a video's start picture (photographers credited) |
| `app/interview.py` | The questions before a photo or video: 10 built-in ones (three languages) taking turns with the AI's |
| `app/project_bot.py` | Storyboard videos: description, length, Stop / Continue / Cancel, editing and redoing clips |
| `app/jobs.py` | Redis job queues: one line for videos, one for photos and edits |
| `app/memory.py` | Remembers each chat's last post |

## Limitations

- **Gemini free tier:** limited requests per day (reset at midnight Pacific time); each message to the bot is one request. On the free tier, Google may use the content to improve its products. When the limit is reached, the local AI takes over until the reset.
- **Small local AI (fallback):** `gemma3:4b` fits in 8 GB of RAM but holds the conversation much less well than Gemini, and its Uzbek is weak.
- **Free GPU quota:** Hugging Face ZeroGPU has daily limits. Edits use more quota than new photos. With Cloudflare set up, photos switch to it automatically (about 100 free a day, reset at 00:00 UTC). Cloudflare can't edit photos, so an edit there makes a new photo with the change.
- **Speed:** new photos take ~20–60 s and edits ~30–90 s; each reply in the conversation takes a few seconds. A storyboard video takes about 2–3 min per 3 seconds on the graphics card (30 s ≈ 25 min), and other users' videos take turns with its clips.
- **Runs on your computer:** the bot only works while `main.py` is running and the computer is online.
- **Licenses:** FLUX.1 Kontext dev is for **non-commercial use only**. Check each model's license before any commercial use.

## Roadmap

- [x] Telegram bot with a Redis queue
- [x] RabbitMQ between Telegram and the bot (gateway process), so restarts lose no messages
- [x] AI photos (Z-Image Turbo) and captions (Ollama)
- [x] Photo edits that keep the photo (FLUX.1 Kontext)
- [x] Gemini conversation that asks before creating, with saved preferences
- [ ] Lightning AI as a fast lane (models kept on disk, warm worker)
- [ ] Kaggle as a batch lane for heavy jobs
- [ ] Personal Flux LoRA (your face or brand style)
- [ ] Voice-over (F5-TTS / XTTS) and subtitles (Whisper)
- [x] Reels and Shorts videos from the photo: Wan 2.2 on this PC's graphics card through ComfyUI (Wan 2.2 14B FP8: about 2.5 min for a 3 s video), then the Hugging Face Space, then an FFmpeg zoom. New post asks the size with buttons, for photos and videos (1:1, 16:9, 4:3, 9:16 or 3:4), and the photo is generated in that size, so nothing is cut. Under the first frame, size buttons make the photo again in another size. Uploaded photos keep their own shape (nearest generator size). Then the bot asks the length (3 or 5 seconds, with a warning about time and the free limit and the video size), then asks if anything should be added; the video starts only after 🎬 Create video.
- [x] Videos up to 30 s: one continuous shot from the user's photo, part by part on the graphics card, questions before it starts, Stop / Continue / Edit / Redo
- [x] Questions before every photo and video: built-in questions taking turns with AI questions about the topic or photo
- [x] Real start pictures for videos from Pexels (pick one of 4, or let the AI draw)
- [ ] Music and subtitles after ✅ Finish
- [ ] Talking avatar from a photo (LivePortrait)
