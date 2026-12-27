# Architecture

How the Content Generator bot is built and what happens inside it, step by step.
Written from the code on 23 Dec 2026. For features and setup, see [README.md](README.md).

The diagrams are in Mermaid: GitHub shows them directly; PyCharm and VS Code may need a Mermaid plugin.

**Contents**

1. [Overview](#1-overview)
2. [Components](#2-components)
3. [Processes and concurrency](#3-processes-and-concurrency)
4. [Workflows](#4-workflows)
5. [AI services and fallbacks](#5-ai-services-and-fallbacks)
6. [Data](#6-data)
7. [Errors and retries](#7-errors-and-retries)
8. [Configuration and startup](#8-configuration-and-startup)
9. [Known gaps](#9-known-gaps)
10. [Where to change things](#10-where-to-change-things)

## 1. Overview

A Telegram bot that turns a conversation into a social media post: an AI photo, a caption with hashtags, and optionally a 3-5 second video.

Three ideas shape the design:

- **Talk first, create later.** Post content is generated only after the user confirms it.
- **Slow work goes through a queue.** Chat handlers put jobs in Redis; workers do the photos, edits and videos, so the chat stays responsive.
- **Generation has backups where possible.** Free services run out or fail, so most steps have a second choice.

```mermaid
flowchart LR
    user(["User"]) <--> tg["Telegram"]
    tg -->|updates| gw["Gateway<br/>gateway.py"]
    gw --> mq[["RabbitMQ<br/>telegram.updates queue"]]
    mq --> bot
    bot -->|replies| tg

    subgraph process["One Python process (main.py)"]
        bot["Bot handlers<br/>bot.py"]
        assistant["Assistant<br/>assistant.py"]
        pw["Photo workers x2<br/>worker.py"]
        vw["Video worker x1<br/>worker.py"]
        bot <--> assistant
    end

    redis[("Redis<br/>job queues + chat state")]
    files[("outputs/<br/>PNG, JPG, MP4")]

    bot -->|add job| redis
    redis -->|photos, edits| pw
    redis -->|videos| vw
    pw -->|results| tg
    vw -->|results| tg
    pw --> files
    vw --> files

    assistant --> chatai["Gemini, then Ollama cloud,<br/>then local Ollama"]
    pw --> photoai["Hugging Face,<br/>then Cloudflare"]
    vw --> videoai["Local ComfyUI, then Hugging Face,<br/>then FFmpeg zoom"]
```

## 2. Components

| File | Responsibility |
|---|---|
| `main.py` | Loads settings, checks Redis and RabbitMQ, starts the bot and 3 workers, sets the Telegram command menu |
| `gateway.py` | Reads Telegram updates and puts them in RabbitMQ (its own process) |
| `app/updates.py` | The RabbitMQ side: the gateway loop, and reading updates into the dispatcher |
| `app/config.py` | Reads `.env` into one read-only `Config` object |
| `app/bot.py` | All Telegram handlers: commands, buttons, uploads, typed messages; creates jobs |
| `app/assistant.py` | The conversation AI: instructions, model order, answer clean-up; also looks at photos (describe, caption, motion) |
| `app/menu.py` | Bot texts and button questions in English, Russian and Uzbek |
| `app/stock.py` | Pexels search and download: real photos offered as a video's start picture |
| `app/interview.py` | Questions before a photo or video: built-in ones taking turns with AI-written ones |
| `app/presets.py` | The six formats and the five selectable sizes |
| `app/conversation.py` | Short-lived chat state in Redis, plus preferences and language |
| `app/memory.py` | The current post and the history of the last 10 |
| `app/jobs.py` | The two Redis queues |
| `app/worker.py` | Runs jobs, sends results, retries failures |
| `app/captions.py` | Local Ollama: writes the plan or caption when the assistant didn't; loads the model at startup |
| `app/image_gen.py` | New photos and edits; crops to the exact size with FFmpeg |
| `app/video_gen.py` | Chooses the video method and encodes the final MP4 |
| `app/comfy.py` | ComfyUI client and the Wan 2.2 workflow |

```mermaid
flowchart TD
    main["main.py"] --> bot["bot.py"]
    main --> worker["worker.py"]
    main --> captions["captions.py"]
    bot --> assistant["assistant.py"]
    bot --> state["conversation.py<br/>memory.py"]
    bot --> jobs["jobs.py"]
    bot --> menu["menu.py"]
    bot --> image["image_gen.py"]
    bot --> worker
    worker --> jobs
    worker --> state
    worker --> menu
    worker --> captions
    worker --> image
    worker --> video["video_gen.py"]
    video --> comfy["comfy.py"]
    video --> image
```

Most modules also use `config.py` and `presets.py`. `bot.py` imports a few shared helpers from `worker.py`, such as the size keyboard and photo preview.

## 3. Processes and concurrency

Two processes. **`gateway.py`** only long-polls Telegram (no public address or webhook needed) and puts each update, as Telegram's raw JSON, in the durable RabbitMQ queue `contentgenerator.telegram.updates`. **`main.py`** does all the bot work on one asyncio event loop; slow blocking calls (Gradio, FFmpeg, ComfyUI) run in threads. Replies go from `main.py` straight to Telegram. With `TELEGRAM_VIA=polling`, `main.py` reads Telegram itself and the gateway and RabbitMQ aren't used.

| Task | Count | Takes from | Why |
|---|---|---|---|
| Gateway (`gateway.py`) | 1 | Telegram | A Redis lock (`contentgenerator:gateway`) stops a second copy, which would get 409 errors |
| Update reader (`main.py`) | up to 32 updates at once | RabbitMQ | Like aiogram's own polling, each update is handled in its own task |
| Photo worker | 2 | `contentgenerator:jobs` | Online services can work in parallel |
| Video worker | 1 | `contentgenerator:jobs:video` | A video needs nearly all of the 16 GB graphics card |
| Warm-up | once | - | Loads the local chat model at startup |

- **Two queues** mean a photo never waits behind a video that takes several minutes.
- **The graphics card is reserved for video.** Local Ollama runs on the CPU (`num_gpu: 0`), and its model is unloaded before each ComfyUI job.
- **Nothing is lost while `main.py` restarts.** The gateway moves Telegram's offset past an update only after RabbitMQ confirmed storing it, and `main.py` acknowledges an update only after its handler finished, so one cut off by a restart is handled again. Duplicates are skipped by `update_id` (Redis key `update:<id>`: the run handling it, then `done` for a day).
- **Run only one copy of the bot.** The Gemini request counter, the Hugging Face pause and the ComfyUI status are kept in memory.

## 4. Workflows

### 4.1 First start and language

```mermaid
flowchart TD
    A["/start or /language"] --> B{"User allowed?"}
    B -->|no| X["Private bot message<br/>with the user's ID"]
    B -->|yes| C["Reset the conversation<br/>and show language buttons"]
    C -->|tap| D["Russian, English or Uzbek"]
    C -->|type| E["Any other language name"]
    D --> F["Save language for 180 days"]
    E --> F
    F --> G["Welcome message<br/>and permanent keyboard"]
```

### 4.2 New post with buttons

Updated 27 Dec 2026: after the topic (a button or typed), `app/interview.py` asks 10 built-in questions (no AI, instant) taking turns with up to 10 questions the AI writes about the topic, then the AI writes the photo from the answers. Videos use the same questions (built-in set for video) before planning. The diagram below shows the older style and mood steps.

```mermaid
flowchart TD
    A["New post"] --> B["Clear the current talk,<br/>size, upload and post"]
    B --> C["Platform:<br/>Instagram, YouTube, Telegram"]
    C --> D["Photo or video"]
    D --> E["Size: 1:1, 16:9, 4:3, 9:16, 3:4"]
    E --> F["Subject"] --> G["Style"] --> H["Mood"]
    H --> I{"Add something?"}
    I -->|tap Create| J["AI writes the image prompt,<br/>caption and hashtags"]
    I -->|type| K["Conversation with the AI (4.3)"]
    F -.->|type at any step| K
    G -.-> K
    H -.-> K
    K -->|user confirms| J
    J --> L["Photo job in the queue (4.4)"]
```

### 4.3 Conversation turn

Every typed message, and every tapped AI suggestion, goes through `handle()` in `bot.py`.

```mermaid
sequenceDiagram
    actor U as User
    participant B as bot.py
    participant R as Redis
    participant A as assistant.py
    participant M as AI model
    U->>B: Message or tapped option
    B->>R: Load history, choices, last post, past posts, preferences, language
    B->>A: respond()
    A->>M: Instructions + context + history
    M-->>A: JSON answer
    A->>A: Clean up and check the fields
    A-->>B: reply, options, brief, action
    B->>U: Reply + list of choices + buttons
    alt chat
        B->>R: Save choices
    else create, edit or video
        B->>R: Add a job
    else full_quality
        B->>U: Original PNG as a file
    end
    B->>R: Save history
```

| Action | Result |
|---|---|
| `chat` | Keep talking; choices are saved |
| `create` | Queue a new post, save lasting preferences, start a fresh conversation |
| `edit` | Queue a change to the photo, the caption or both |
| `video` | Queue a video of the last photo, start a fresh conversation |
| `full_quality` | Send the original PNG |

Safety checks on the AI's answer:

- `create` without an image prompt, or `edit` without a change, becomes `chat`.
- `edit`, `video` and `full_quality` become `chat` when there is no last post.
- A second `create` right after a first one is refused, so a "thanks" can't create a duplicate.

### 4.4 Creating a photo

```mermaid
sequenceDiagram
    actor U as User
    participant B as bot.py
    participant Q as Redis queue
    participant W as Photo worker
    participant G as Image services
    B->>U: Status: in the queue
    B->>Q: Add job
    Q->>W: Next job
    opt The assistant gave no caption
        W->>W: Local Ollama writes the whole plan
    end
    W->>U: Status: generating
    W->>G: Image prompt + size
    G-->>W: Image
    W->>W: FFmpeg: exact size PNG + small JPEG preview
    W->>U: Photo
    W->>Q: Save as last post and in history
    W->>U: Caption with hashtags
    opt Video format
        W->>U: Is this the right first frame?
    end
```

If the local AI fails here too, the user's idea is used as the image prompt and the photo is sent without a caption.

### 4.5 Editing a post

```mermaid
flowchart TD
    A["User writes a change"] --> B["AI turns it into<br/>an English edit command"]
    B --> C{"What changes?"}
    C -->|photo or both| D{"Photo file exists?"}
    D -->|no| X["Explain that it can't be edited"]
    D -->|yes| E{"Hugging Face works?"}
    E -->|yes| F["FLUX.1 Kontext edits<br/>the same photo"]
    E -->|no| G["Cloudflare makes a NEW photo<br/>from the description + change"]
    F --> H["Send the photo"]
    G --> H
    H --> I{"Caption too?"}
    C -->|caption| J["Use the AI's new caption,<br/>or rewrite it with local Ollama"]
    I -->|yes| J
    I -->|no| K["Save as the last post"]
    J --> K
    K --> L["Video formats: ask about<br/>the first frame again if the photo changed"]
```

Each edit starts from the version that was current when the edit was requested. The user is told when the backup had to remake the photo.

### 4.6 Making a video

A video always starts from a finished photo, which becomes its first frame.

```mermaid
flowchart TD
    A["First frame shown"] --> B{"User's answer"}
    B -->|another size| C["Make the photo again<br/>in that size"] --> A
    B -->|types a change| D["Edit the photo (4.5)"] --> A
    B -->|looks good| E["Length: 3 or 5 seconds"]
    E --> F{"Anything to add?"}
    F -->|tap Create video| G["Use the planned motion"]
    F -->|type motion| H["AI writes the motion"]
    G --> I{"Motion known?"}
    H --> I
    I -->|no| J["AI looks at the photo<br/>and describes the motion"]
    I -->|yes| K["Video queue"]
    J --> K
    K --> L{"ComfyUI running?"}
    L -->|yes| M["Wan 2.2 on this PC"]
    L -->|no| N["Wan 2.2 on Hugging Face"]
    M -->|fails| N
    N -->|fails| O["FFmpeg slow zoom"]
    M --> P["FFmpeg: final size, 30 fps, H.264"]
    N --> P
    P --> Q["Send the video"]
    O --> Q
```

- Another size is offered only for AI photos. The user's own photo has no prompt to remake it from.
- Local videos are made at about 480p and 16 fps, then scaled up. They have no sound.
- Measured times on this PC: about 3.5 min for 3 s and 6 min for 5 s.
- When the user complains about a finished video, the AI remakes it with a new motion description.

### 4.7 The user's own photo

```mermaid
flowchart TD
    A["User sends a photo"] --> B{"JPG, PNG or WebP,<br/>up to 20 MB?"}
    B -->|no| X["Politely refused,<br/>not downloaded"]
    B -->|yes| C["Save to outputs/<br/>and clear the current talk"]
    C --> D["Choose platform"]
    D --> E["Edit, video or caption"]
    E --> F["Choose size<br/>(star = closest to the photo)"]
    F --> G["Crop from the center;<br/>AI describes the photo"]
    G -->|edit| H["User writes the change (4.5)"]
    G -->|video| I["First frame (4.6)"]
    G -->|caption| J["AI writes a caption"]
    C -.->|types instead of tapping| K["Closest size chosen automatically;<br/>the AI talks about this photo"]
```

The description exists because the conversation AI receives only text and can't see the photo.

### 4.8 History

History lists the last 10 posts. Tapping one sends its photo and caption again and makes it the current post, so it can be edited or turned into a video.

## 5. AI services and fallbacks

| Task | First | Second | Third |
|---|---|---|---|
| Conversation | Gemini | Ollama cloud model | Local `gemma3:4b` |
| Looking at a photo | Gemini | Local `gemma3:4b` | Continue without it (captions: error message) |
| Plan or caption in the worker | Local `gemma3:4b` | New post: idea as the prompt, no caption | - |
| New photo | Z-Image Turbo (Hugging Face) | FLUX.1 schnell (Cloudflare) | - |
| Photo edit | FLUX.1 Kontext (Hugging Face) | New photo on Cloudflare | - |
| Video | Wan 2.2 (local ComfyUI) | Wan 2.2 (Hugging Face) | FFmpeg zoom |

```mermaid
flowchart TD
    A["Conversation message"] --> B{"Under 12 Gemini requests<br/>in the last 60 s?"}
    B -->|yes| C["Gemini"]
    C -->|"no answer in 2.5 s"| D["Send a second request,<br/>use the first answer"]
    C -->|answers| Z["Reply"]
    D -->|answers| Z
    B -->|no| E{"Cloud model configured?"}
    C -->|fails| E
    D -->|fails| E
    E -->|yes| F["Ollama cloud"]
    E -->|no| G["Local Ollama on the CPU"]
    F -->|answers| Z
    F -->|fails or empty| G
    G -->|answers| Z
    G -->|fails| Y["Ask the user to try again"]
```

- **Gemini budget:** 12 requests a minute by default, below the free limit of 15. Second requests and photo questions count too.
- **Hugging Face pause:** after a quota error, photos and edits go straight to Cloudflare for an hour, if Cloudflare is configured.
- **ComfyUI check:** the bot checks at most every 30 seconds whether ComfyUI is running.
- **License:** FLUX.1 Kontext dev is for non-commercial use only.

## 6. Data

There is no SQL database. State is in Redis, and media files are in `outputs/`.

### Redis keys

All keys start with `contentgenerator:`. Chat keys end with the chat ID.

| Key | Contents | Kept for |
|---|---|---|
| `jobs` | Queue: photos and edits | Until taken |
| `jobs:video` | Queue: videos | Until taken |
| `update:<update_id>` | Telegram update being handled, then `done` (skips duplicates) | 1 hour, then 1 day |
| `gateway` | The running gateway's lock | 60 s, renewed |
| `chat:<id>` | Conversation, last 30 messages | 2 days |
| `brief:<id>` | Choices for the post being discussed | 2 days |
| `options:<id>` | The AI's last answer buttons | 2 days |
| `wizard:<id>` | Current step of the button questions | 2 days |
| `size:<id>` | Chosen size | 2 days |
| `video:<id>` | Video questions: photo, length | 2 days |
| `upload:<id>` | Photo waiting for a choice | 2 days |
| `lang_wait:<id>` | Waiting for a typed language | 2 days |
| `last:<id>` | Current post, used for edits and videos | 7 days |
| `posts:<id>` | Last 10 posts | 90 days |
| `prefs:<id>` | Format, style, caption tone and language, things to avoid | 180 days |
| `lang:<id>` | Chosen language | 180 days |

### Jobs

Every job has `chat_id`, `status_message_id` and `preset`. The other fields decide its type:

| Type | Recognized by | Other fields |
|---|---|---|
| New post | Neither of the below | `idea`, `brief`, `resolution`, `plan` |
| Edit | `base` and `change` | `target`, `new_caption`, `idea` |
| Video | `video: true` | `image_path`, `motion`, `seconds`, `size` |

### Files in `outputs/`

| File | Contents |
|---|---|
| `<time>_<format>_<seed>.png` | Full-quality photo; `_edit`, `_upload` or `_cf` (Cloudflare) in the name shows its origin |
| `<photo>.preview.jpg` | Small copy sent to Telegram |
| `<photo>.mp4` | Video; a remake replaces the old one |
| `upload_<chat>_<file>.<ext>` | The user's original photo |

## 7. Errors and retries

```mermaid
flowchart TD
    A["Take a job"] --> B["Run it"]
    B -->|success| C["Status: done"]
    B -->|error| D{"First attempt, and not a<br/>quota or impossible-edit error?"}
    D -->|yes| E["Status: retrying"] --> F["Back to the end of the queue"] --> A
    D -->|no| G["Status: friendly error message"]
```

- Each job gets at most 2 attempts.
- If Redis stops answering, workers try again every 3 seconds.
- If a worker task ends unexpectedly, it is logged as critical. It isn't restarted automatically.
- Buttons from old messages are recognized and answered with a short notice instead of acting on the wrong post.

## 8. Configuration and startup

`start.bat` is the normal way to start on Windows:

```mermaid
flowchart LR
    A["start.bat"] --> B{".env exists?"}
    B -->|no| X["Stop with a message"]
    B -->|yes| C["Redis service"] --> R["RabbitMQ service"] --> D["Ollama"] --> E["ComfyUI, minimized"] --> W["gateway.py, minimized"] --> F["main.py"]
    F --> G["Check Redis<br/>and RabbitMQ"] --> H["Set the menu,<br/>start 3 workers"] --> I["Read updates<br/>from RabbitMQ"]
```

Each service is started only if it isn't already running.

| Setting | Needed? | Purpose |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | **Required** | The bot's identity |
| `ALLOWED_USER_IDS` | Recommended | Who may use the bot; **empty means anyone** |
| `GEMINI_API_KEY` | Recommended | Main conversation AI |
| `HF_TOKEN` | Recommended | More free Hugging Face quota |
| `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN` | Optional | Backup photos |
| `PEXELS_API_KEY` | Optional | Real Pexels photos offered as a video's start picture; without it the AI draws it |
| `OLLAMA_CLOUD_MODEL` | Optional | Second conversation AI |
| `GEMINI_MODEL`, `GEMINI_RPM_BUDGET` | Has default | Gemini model and requests per minute |
| `TELEGRAM_VIA` | Has default | `rabbitmq` (gateway + queue) or `polling` (`main.py` reads Telegram itself) |
| `RABBITMQ_URL` | Has default | `amqp://guest:guest@127.0.0.1:5672/`; the `guest` account works only from this PC |
| `REDIS_URL`, `OLLAMA_URL`, `COMFY_URL` | Has default | Local service addresses; an empty `COMFY_URL` turns local video off |
| `OLLAMA_MODEL`, `IMAGE_SPACE`, `EDIT_SPACE`, `VIDEO_SPACE` | Has default | Models and Spaces |

FFmpeg and ffprobe must also be on the system `PATH`.

## 9. Known gaps

Found by reading the code; none of these were tested.

| Gap | Effect |
|---|---|
| The chosen size isn't cleared after a post is created | If the user then types a new idea instead of tapping New post, the old size can be used for up to 2 days, even for another format |
| A job leaves Redis as soon as a worker takes it | If the bot stops in the middle of a job, that job is lost |
| No lock per chat | Two quick messages can overwrite each other's history; two quick edits can both start from the same photo, so one change is lost |
| `outputs/` is never cleaned | Disk use keeps growing |
| Status, error and video caption texts are only in English | Russian and Uzbek users see mixed languages |
| The chosen size disappears from the list of choices after the first question | Display only; the photo still gets the right size |
| `VIDEO_OFFER`, `VIDEO_NO` and `nearest_shape` are leftovers | Dead or legacy code that can be removed |
| No automated tests in the repository | Changes must be checked by hand |

## 10. Where to change things

| To change | Edit |
|---|---|
| Formats or sizes | `app/presets.py`; sizes must match those the Z-Image Space offers |
| Button texts, topics, styles, translations | `app/menu.py` |
| How the AI talks and what it asks | `INSTRUCTIONS` in `app/assistant.py` |
| A new AI action | `ACTIONS`, `INSTRUCTIONS` and `_clean()` in `app/assistant.py`, then `handle()` in `app/bot.py` |
| A new job type | `process()` in `app/worker.py`, and `_key()` in `app/jobs.py` if it needs the graphics card |
| Photo services | `generate()` and `edit()` in `app/image_gen.py` |
| Video services | `animate()` in `app/video_gen.py`; the local workflow is `video()` in `app/comfy.py` |
| Number of photo workers | `PHOTO_WORKERS` in `main.py` |
