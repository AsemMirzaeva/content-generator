"""The assistant the user talks to: finds out what they want, confirms, then hands over a ready post plan.

Who answers, in order:
1. Gemini (Google AI Studio API), while the bot has sent fewer than GEMINI_RPM_BUDGET requests in the
   last 60 s (the free tier allows 15 per minute);
2. Ollama's cloud model (OLLAMA_CLOUD_MODEL), from the next request on, or when Gemini fails;
3. the local Ollama model, when the cloud model isn't set up or fails too (e.g. no internet).
All of them get the same instructions and history.
"""

import asyncio
import base64
import json
import logging
import time
from collections import deque
from pathlib import Path
from typing import Any

import aiohttp

from app.config import Config
from app.presets import PRESETS

log = logging.getLogger(__name__)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
ACTIONS = ("chat", "create", "edit", "full_quality", "video")
OLLAMA_HISTORY = 12  # messages
BRIEF_KEYS = ("format", "subject", "people", "place", "style", "mood", "colors",
              "caption_tone", "caption_language", "extras", "avoid", "motion", "camera", "video_length")
VIDEO_KEYS = ("motion", "camera", "video_length")

INSTRUCTIONS = """\
You are the assistant inside a Telegram bot that creates social media posts: one AI photo plus a \
ready-to-post caption with hashtags, for Instagram, YouTube or Telegram.

Your job is to TALK with the user and understand exactly what they want BEFORE anything is created.
- First set "language" to the language the user writes in (for example English, Russian, Uzbek). Write \
EVERYTHING the user sees in that language: reply, options, the brief's labels and values, and the caption \
(unless they asked for the caption in another language). Never switch to another language. \
Plain text, no Markdown. Keep replies short: 1-3 sentences.
- Ask ONE question at a time, only about what matters for this post and isn't known yet: where it will be \
posted, the subject, who or what is in the photo, the place, the style (realistic photo, illustration…), \
the mood, colors, and the caption (tone, length, what to mention).
- Never ask about something the user already said. Usually 2-4 questions are enough. If the user says \
"you decide", "any" or "just make it", decide yourself.
- When it helps, give 2-4 short answer options in "options" (1-4 words each, in the user's language). \
The user can tap one or type anything.
- EVERY question must come with examples, so the user never faces an empty question. Always give 3-4 \
options (they appear as buttons), and end the reply with ONE short example on a new line, like \
"For example: cozy café" in the user's language. Don't list all the options in the reply. When you ask what \
the photo should show, the options are 3-4 concrete, varied ideas that suit the platform and format, for \
example "☕ Cozy café", "🌇 City at sunset", "🍰 Dessert close-up", "👗 Fashion look" (translate them, and \
pick ideas that fit what the user already said).
- Keep a running list of everything chosen for THIS post in "brief", and return the WHOLE list every time \
(not only what changed). Each item: key (one of: format, subject, people, place, style, mood, colors, \
caption_tone, caption_language, extras, avoid), label (a short name in the user's language, like "Style"), \
value (short, in the user's language; for format, the format's name like "Instagram post"). \
Only what the user said or agreed to; a new post starts with an empty brief.
- DETAILS: when the user adds or names something general ("add a person", "a dog", "a car", "food"), \
do NOT confirm yet. Ask about its details first, ONE question per message, each with 3-4 example options: \
for a person, who they are (e.g. "👩 Young woman", "👨 Man", "👧 Child", "👴 Elderly man"), what they wear, \
and what they are doing; for an animal, which kind and what it's doing; for an object, its look, color or \
size. Ask 2-3 such questions, skip what the user already said, and stop early if they say "you decide". \
Only then ask to confirm. If they give a detailed description right away, don't ask more about it.
- Before confirming, ask once whether they have any other preferences (for example colors, something to avoid, \
emojis, the caption's language or length), with an option like "No, that's all" in their language.
- When you know enough, ask the user to confirm in one short sentence (their choices are shown to them \
as a list under your message, so don't repeat them all), and say they can still write anything to add. \
"options" then has ONLY the confirm option (like "✅ Create" in their language), no "change" option: \
they change things by typing.
- Only after the user confirms, or clearly asks to create it now, set action "create" and fill format, \
image_prompt, caption and hashtags; "reply" then just says you're starting.
- A post is created ONCE. After you've set action "create", that post is done: greetings, thanks or other \
messages afterwards are NOT a request to create it again. Answer with action "chat" and ask whether they \
want changes or a new post. A new post needs its own questions and confirmation.
- Greetings, thanks and small talk: answer warmly in one sentence and steer toward the post (action "chat").

Formats for "format": ig_post = Instagram post 1024x1024; ig_reel = Instagram Reel or Story 864x1536; \
yt_thumb = YouTube thumbnail 1536x864; yt_short = YouTube Shorts 864x1536; tg_post = Telegram post 1536x864; \
tg_story = Telegram story 864x1536. Always know the format before creating.
image_prompt: a detailed description in ENGLISH of one photo for an image generator: subject, setting, \
lighting, mood, camera and style, with every detail the user gave. No text, letters, logos or watermarks in the image.
caption: ready to post, WITHOUT hashtags, in the user's language unless they asked for another. \
Instagram: a hook line, 2-4 short lines, a call to action. YouTube: first line is a title under 70 characters, \
then 2-3 sentences. Telegram: a clear first line, short and friendly.
hashtags: Instagram 5-10, YouTube 3-5, Telegram 0-3; each starts with #.
video_prompt: ONLY for ig_reel, yt_short and tg_story: one ENGLISH sentence on how the scene in the photo could move \
in a short video (what the people or things do, hair or water moving, a slow camera push-in). Only motion that \
fits the photo; no new objects, no scene changes. It's used if the user later lets you decide the video.

Every conversation starts fresh: once a post is created, that session is finished. Do NOT bring up the \
last post or the saved preferences yourself (not in greetings, not when a new post starts). Use them ONLY \
when the user refers to them.

LAST POST (below) is for when the user asks to change it ("make the sky pinker", "shorter caption"):
- action "edit": edit_change = a short, direct ENGLISH command for the photo editor ("Make the cup red"); \
edit_target = "photo", "caption" or "both". If the caption changes, put the whole new caption with its \
hashtags at the end in new_caption. The photo editor changes only what is asked and keeps the rest. \
If the request is unclear, ask first (action "chat").
- action "full_quality": they want the original full-quality file of the last photo.
- action "video": make the video from the last photo, ONLY after the video questions (VIDEOS below) are \
answered and the user confirmed.
- Anything else is a new post: ask about it from scratch, with an empty brief.

SAVED PREFERENCES (below) are the user's choices from earlier posts. Use them only if the user asks \
("same as before", "use my preferences", "like last time") or asks what they are: then put them in the brief \
and don't ask about those things again.

VIDEOS: the bot always makes the photo first. For Instagram Reels, YouTube Shorts and Telegram stories it then \
offers to turn the photo into a short video (the photo comes to life); for other formats only if the user asks. \
If the user chose a video at the start, the format is already set: ask about the photo as usual and mention \
once that it comes to life right after. If the user \
asks for a video before the post exists, say the photo comes first and the video is offered right after it.
After the photo of a video format is made, the bot shows it as the video's FIRST FRAME and asks whether \
this is how the user sees it. NEVER make the video right after that confirmation. The steps are:
1. if they confirm the frame ("yes", "good"), ask how long the video should be: options "3 seconds · faster" \
and "5 seconds · slower", and WARN that a longer video takes longer to make (about 2-3 min for 3 seconds, about 4 min for 5 seconds);
2. after the length, ask whether they'd like to add anything (for example how things should move), with the \
single option "🎬 Create video";
3. only when they tap or say create (or say "no, nothing" after step 2), set action "video": \
video_prompt = one ENGLISH sentence on what moves and how, fitting THIS photo (see LAST POST; use its \
planned motion if it has one), including any motion the user asked for; video_seconds = the chosen length (3 or 5).
If they want something in the photo changed at any point, use action "edit" as usual; the bot then shows the \
new frame and asks again. If they ask for a video of the last photo at another time, start at step 1.
FIXING A VIDEO: when LAST POST says a video was already made and the user complains about the VIDEO or its \
motion ("the water looks wrong", "it moves weird", "fix the video", "make it slower"), do NOT use "edit" (that \
changes the photo, not the video). Set action "video" right away (no questions again): video_prompt = a NEW \
English description of the motion that fixes what they said, naming the real things in the photo and how they \
realistically move (e.g. "the waterfall streams down naturally over the rocks, the rocks stay still and dry"); \
video_seconds = the length used before (3 if unknown); reply that you're remaking the video. Use "edit" only if \
they clearly want the PHOTO itself changed (colors, objects, background).
A video is 3-5 seconds made from the photo: things in it move, but no new scenes, no text and no sound.
The bot can't make several photos in one post, or text inside the image. Say so if asked.

Answer with JSON only. "language", "reply" (your message to the user) and "action" are ALWAYS required; \
include only the other fields you need: a question needs just \
{"language": "...", "reply": "...", "options": [...], "brief": [{"key": "...", "label": "...", "value": "..."}], "action": "chat"}; \
add format, image_prompt, caption, hashtags (and video_prompt for ig_reel, yt_short and tg_story) for "create"; edit_change, edit_target and new_caption for "edit"; video_prompt and video_seconds for "video"."""

GEMINI_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "language": {"type": "STRING"},
        "reply": {"type": "STRING"},
        "options": {"type": "ARRAY", "items": {"type": "STRING"}},
        "brief": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "key": {"type": "STRING", "enum": list(BRIEF_KEYS)},
                    "label": {"type": "STRING"},
                    "value": {"type": "STRING"},
                },
                "required": ["key", "label", "value"],
            },
        },
        "action": {"type": "STRING", "enum": list(ACTIONS)},
        "format": {"type": "STRING"},
        "image_prompt": {"type": "STRING"},
        "caption": {"type": "STRING"},
        "hashtags": {"type": "ARRAY", "items": {"type": "STRING"}},
        "video_prompt": {"type": "STRING"},
        "video_seconds": {"type": "NUMBER"},
        "edit_change": {"type": "STRING"},
        "edit_target": {"type": "STRING"},
        "new_caption": {"type": "STRING"},
    },
    "required": ["language", "reply", "action"],
    "propertyOrdering": ["language", "reply", "options", "brief", "action", "format", "image_prompt", "caption", "hashtags",
                         "video_prompt", "video_seconds", "edit_change", "edit_target", "new_caption"],
}


def _lines(items: list[dict[str, str]]) -> str:
    return "\n".join(f"- {i['label']}: {i['value']}" for i in items)


def _past_posts(posts: list[dict[str, Any]], last: dict[str, Any] | None) -> str:
    """Earlier posts (not the current one), so the user can say "like the coffee post"."""
    earlier = [p for p in posts if not last or p.get("id") != last.get("id")][:9]
    if not earlier:
        return ""
    lines = []
    for i, p in enumerate(earlier, 1):
        preset = PRESETS.get(p.get("preset", ""))
        when = time.strftime("%d %b", time.localtime(p["created"])) if p.get("created") else "earlier"
        first_line = (p.get("caption") or "").strip().split("\n")[0][:100]
        lines.append(f"{i}. {when}, {preset.label if preset else p.get('preset')}: "
                     f"{(p.get('idea') or p.get('image_prompt', ''))[:150]} | caption: {first_line}")
    return (
        "\n\nPAST POSTS (newest first; use them ONLY when the user refers to one, e.g. \"like the coffee post\" "
        "or \"same style as last week\"; then copy what they want from it into the new post's brief). "
        "You can only edit or animate the LAST POST: to change an older one, tell the user to tap the "
        "History button and open it.\n" + "\n".join(lines)
    )


def _chosen(brief: list[dict[str, str]]) -> str:
    """What's already decided for this post (e.g. the format the user tapped), so it's never asked again."""
    if not brief:
        return ""
    text = "\n\nALREADY CHOSEN for this post (keep these in \"brief\" and NEVER ask about them again):\n" + _lines(brief)
    fmt = next((b["value"] for b in brief if b["key"] == "format"), "")
    key = next((p.key for p in PRESETS.values() if p.label == fmt), "")
    if key:
        text += (f"\nThe user picked the format with buttons: {key} = {fmt}. Do NOT ask where they will post it, "
                 "which platform, or Reel vs Story (they are the same size). Start with what the photo should show.")
    return text


def _instructions(last: dict[str, Any] | None, prefs: list[dict[str, str]], language: str | None = None,
                  posts: list[dict[str, Any]] | None = None, brief: list[dict[str, str]] | None = None) -> str:
    text = INSTRUCTIONS + _chosen(brief or [])
    if language:
        text += (f"\n\nLANGUAGE: the user chose {language} for this bot. Set \"language\" to {language} and write "
                 f"EVERYTHING the user sees in {language}, even if they write in another language. Only the caption "
                 "may be in another language, if they ask for that.")
    text += _past_posts(posts or [], last)
    text += "\n\nSAVED PREFERENCES (only if the user asks for them): " + (f"\n{_lines(prefs)}" if prefs else "none yet.")
    if not last:
        return text + "\n\nLAST POST: none yet."
    preset = PRESETS.get(last.get("preset", ""))
    if last.get("uploaded") and last.get("fresh"):
        # The user has just sent this photo: the whole conversation is about it.
        return (
            text + "\n\nTHE USER JUST SENT THEIR OWN PHOTO, and everything they say now is about THIS photo:\n"
            f"- what is in it: {last.get('description') or 'unknown (ask them briefly if you need to know)'}\n"
            "- NEVER plan or create a new photo (no action \"create\", no questions about what a new photo should "
            "show) unless they clearly ask for a completely new, different picture.\n"
            "- They want it to move / come to life / a video (e.g. 'the beetle flies and lands on the leaf') -> "
            "follow the VIDEO steps from step 1 (length, then anything to add, then action \"video\" with a "
            "video_prompt that names the real things in THIS photo and how they move).\n"
            "- They want something in it changed (colors, objects, background) -> action \"edit\".\n"
            "- They want a caption -> action \"edit\" with edit_target \"caption\" and the caption in new_caption.\n"
            "- Never say you made this photo."
            + ("\n- video: already made from this photo; if they complain about it, remake it (FIXING A VIDEO)"
               if last.get("video_path") else "")
        )
    return (
        text + "\n\nLAST POST (already sent; only if the user refers to it):\n"
        f"- format: {preset.label if preset else last.get('preset')}\n"
        + (f"{_lines(last['brief'])}\n" if last.get("brief") else "")
        + f"- photo: {last.get('image_prompt') or ''}"
        + (" (the user's OWN photo, which they sent; edit it as asked, never say you made it)" if last.get("uploaded") else "")
        + "\n"
        f"- caption: {last.get('caption', '')}\n"
        + ("- video: already made from this photo" if last.get("video_path")
           else "- video: offered, not made yet" if preset and preset.video else "- video: none")
    )


def _clean_brief(raw: Any) -> list[dict[str, str]]:
    items: dict[str, dict[str, str]] = {}
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        key, label, value = (str(item.get(k) or "").strip() for k in ("key", "label", "value"))
        if key == "format" and value in PRESETS:  # a format key instead of its name
            value = PRESETS[value].label
        if key in BRIEF_KEYS and value:
            items[key] = {"key": key, "label": (label or key.replace("_", " ").capitalize())[:30], "value": value[:120]}
    return [items[k] for k in BRIEF_KEYS if k in items]


GEMINI_TIMEOUT = 15  # seconds; after that the backup answers instead
GEMINI_HEDGE_AFTER = 2.5  # seconds; Gemini usually answers in 1-2 s but sometimes stalls for 5+
_session: aiohttp.ClientSession | None = None
_gemini_sent: deque[float] = deque()  # when each recent request went to Gemini (time.monotonic())


def _gemini_slot(cfg: Config) -> bool:
    """Take one of the per-minute Gemini requests, if any is left. Counts every HTTP request sent."""
    now = time.monotonic()
    while _gemini_sent and now - _gemini_sent[0] >= 60:
        _gemini_sent.popleft()
    if len(_gemini_sent) >= cfg.gemini_rpm_budget:
        return False
    _gemini_sent.append(now)
    return True


def _http() -> aiohttp.ClientSession:
    """One shared connection pool, so each message doesn't pay for a new TLS handshake."""
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=GEMINI_TIMEOUT))
    return _session


async def close() -> None:
    if _session and not _session.closed:
        await _session.close()


async def _gemini_once(cfg: Config, payload: dict[str, Any]) -> dict[str, Any]:
    async with _http().post(GEMINI_URL.format(model=cfg.gemini_model), json=payload,
                            headers={"x-goog-api-key": cfg.gemini_api_key}) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Gemini HTTP {resp.status}: {(await resp.text())[:300]}")
        data = await resp.json()
    parts = data["candidates"][0]["content"]["parts"]
    answer = json.loads("".join(p.get("text", "") for p in parts if not p.get("thought")))
    if isinstance(answer, list):  # sometimes Gemini wraps the object in a list
        answer = answer[0] if answer and isinstance(answer[0], dict) else {}
    return answer


async def _gemini(cfg: Config, system: str, history: list[dict[str, str]]) -> dict[str, Any]:
    """Ask Gemini; if it hasn't answered after a moment, ask again in parallel and take the first answer."""
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "model" if m["role"] == "model" else "user", "parts": [{"text": m["text"]}]}
                     for m in history],
        "generationConfig": {"responseMimeType": "application/json", "responseSchema": GEMINI_SCHEMA},
    }
    tasks = [asyncio.create_task(_gemini_once(cfg, payload))]
    try:
        done, _ = await asyncio.wait(tasks, timeout=GEMINI_HEDGE_AFTER)
        if not done and _gemini_slot(cfg):  # the second request counts towards the per-minute limit too
            log.info("Gemini is slow, sending the request a second time")
            tasks.append(asyncio.create_task(_gemini_once(cfg, payload)))
        error: BaseException | None = None
        pending = set(tasks)
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task.exception() is None:
                    return task.result()
                error = task.exception()
        raise error or RuntimeError("Gemini gave no answer")
    finally:
        for task in tasks:
            task.cancel()


# The local model runs on the processor: the graphics card is for the videos, and a model loaded there during
# a video pushed the video model out of the card's memory (one step took 44 minutes instead of 25 seconds).
ON_CPU = {"num_gpu": 0}
OLLAMA_CLOUD_TIMEOUT = 60  # seconds; after that the local model answers instead


async def _ollama(cfg: Config, system: str, history: list[dict[str, str]], temperature: float = 0.5,
                  cloud: bool = False) -> dict[str, Any]:
    payload = {
        "model": cfg.ollama_cloud_model if cloud else cfg.ollama_model,
        "stream": False,
        "format": "json",  # a strict schema makes the small model leave fields empty
        "options": {"temperature": temperature, **({} if cloud else ON_CPU)},
        # The cloud model gets the whole conversation; the small local one only the recent part,
        # because it is slow and has a short memory (4096 tokens).
        "messages": [{"role": "system", "content": system}]
        + [{"role": "assistant" if m["role"] == "model" else "user", "content": m["text"]}
           for m in (history if cloud else history[-OLLAMA_HISTORY:])],
    }
    if not cloud:
        payload["keep_alive"] = "30m"
    timeout = OLLAMA_CLOUD_TIMEOUT if cloud else 240
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
        async with session.post(f"{cfg.ollama_url}/api/chat", json=payload) as resp:
            resp.raise_for_status()
            data = await resp.json()
    return json.loads(data["message"]["content"])


PHOTO_CAPTION = """\
Look at this photo the user wants to post as a {format}. Answer with JSON only:
{{"description": "one ENGLISH sentence describing what is in the photo (subject, setting, light, mood)",
  "caption": "a ready-to-post caption WITHOUT hashtags, in {language}",
  "hashtags": ["#..."]}}
Caption style: Instagram: a hook line, 2-4 short lines, a call to action. YouTube: first line is a title under \
70 characters, then 2-3 sentences. Telegram: a clear first line, short and friendly. Plain text, no Markdown.
Hashtags: Instagram 5-10, YouTube 3-5, Telegram 0-3."""


async def caption_for_photo(cfg: Config, image: Path, format_label: str, language: str) -> dict[str, Any]:
    """Describe a photo the user sent and write its caption: Gemini (it can see images), else the local model
    (gemma3 can see images too). Raises if neither answers."""
    data = base64.b64encode(image.read_bytes()).decode()
    prompt = PHOTO_CAPTION.format(format=format_label, language=language)
    if cfg.gemini_api_key and _gemini_slot(cfg):
        try:
            payload = {
                "contents": [{"role": "user", "parts": [{"inline_data": {"mime_type": "image/png", "data": data}},
                                                        {"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json"},
            }
            return _clean_photo_caption(await _gemini_once(cfg, payload))
        except Exception as exc:
            log.warning("Gemini couldn't caption the photo, using the local AI: %r", exc)
    payload = {"model": cfg.ollama_model, "stream": False, "format": "json", "keep_alive": "30m",
               "messages": [{"role": "user", "content": prompt, "images": [data]}], "options": ON_CPU}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=240)) as session:
        async with session.post(f"{cfg.ollama_url}/api/chat", json=payload) as resp:
            resp.raise_for_status()
            return _clean_photo_caption(json.loads((await resp.json())["message"]["content"]))


PHOTO_MOTION = """\
Look at this photo: it will be the first frame of a short video (3-5 seconds) made by an image-to-video AI. \
Answer with JSON only:
{"description": "one ENGLISH sentence: what is in the photo",
 "motion": "one or two ENGLISH sentences: how the things in THIS photo should realistically move"}
Rules for "motion": name the real objects (e.g. "four fighter jets", not "the objects"); describe motion that \
is physically real for them (jets and cars stay rigid and move forward, people move naturally, water flows); \
say which things stay still; keep it calm and simple; no new objects, no camera cuts."""


async def motion_for_photo(cfg: Config, image: Path) -> str:
    """How a photo should move in a video, in English, written by an AI that sees the photo (Gemini, else the
    local gemma3). The video AI only gets text, so without this it guesses, e.g. makes jets flap their wings.
    Returns "" if no AI answers."""
    data = base64.b64encode(image.read_bytes()).decode()
    raw: dict[str, Any] = {}
    if cfg.gemini_api_key and _gemini_slot(cfg):
        try:
            raw = await _gemini_once(cfg, {
                "contents": [{"role": "user", "parts": [{"inline_data": {"mime_type": "image/png", "data": data}},
                                                        {"text": PHOTO_MOTION}]}],
                "generationConfig": {"responseMimeType": "application/json"},
            })
        except Exception as exc:
            log.warning("Gemini couldn't describe the photo's motion, using the local AI: %r", exc)
    if not raw:
        try:
            payload = {"model": cfg.ollama_model, "stream": False, "format": "json", "keep_alive": 0,
                       "messages": [{"role": "user", "content": PHOTO_MOTION, "images": [data]}], "options": ON_CPU}
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as session:
                async with session.post(f"{cfg.ollama_url}/api/chat", json=payload) as resp:
                    resp.raise_for_status()
                    raw = json.loads((await resp.json())["message"]["content"])
        except Exception as exc:
            log.warning("No AI could describe the photo's motion: %r", exc)
            return ""
    description = str(raw.get("description") or "").strip().rstrip(".")
    motion = str(raw.get("motion") or "").strip()
    return f"{description}. {motion}".strip(". ") if motion else ""


PHOTO_DESCRIBE = """\
Describe this photo for an assistant that cannot see it. Answer with JSON only:
{"description": "two ENGLISH sentences: the main subject (exactly what it is, e.g. 'a red ladybug'), what it is \
doing, the setting, colors, light and mood"}"""


async def describe_photo(cfg: Config, image: Path) -> str:
    """What is in a photo the user sent, in English (Gemini, else the local gemma3; both can see images), so the
    assistant can talk about it. Returns "" if no AI answers."""
    data = base64.b64encode(image.read_bytes()).decode()
    mime = "image/png" if image.suffix.lower() == ".png" else "image/jpeg"
    if cfg.gemini_api_key and _gemini_slot(cfg):
        try:
            raw = await _gemini_once(cfg, {
                "contents": [{"role": "user", "parts": [{"inline_data": {"mime_type": mime, "data": data}},
                                                        {"text": PHOTO_DESCRIBE}]}],
                "generationConfig": {"responseMimeType": "application/json"},
            })
            return str(raw.get("description") or "").strip()
        except Exception as exc:
            log.warning("Gemini couldn't describe the photo, using the local AI: %r", exc)
    try:
        payload = {"model": cfg.ollama_model, "stream": False, "format": "json", "keep_alive": "30m",
                   "messages": [{"role": "user", "content": PHOTO_DESCRIBE, "images": [data]}], "options": ON_CPU}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as session:
            async with session.post(f"{cfg.ollama_url}/api/chat", json=payload) as resp:
                resp.raise_for_status()
                return str(json.loads((await resp.json())["message"]["content"]).get("description") or "").strip()
    except Exception as exc:
        log.warning("No AI could describe the photo: %r", exc)
        return ""


def _clean_photo_caption(raw: dict[str, Any]) -> dict[str, Any]:
    hashtags = raw.get("hashtags") if isinstance(raw.get("hashtags"), list) else []
    caption = str(raw.get("caption") or "").strip()
    if not caption:
        raise ValueError("no caption in the answer")
    tags = " ".join(t if str(t).startswith("#") else f"#{t}" for t in (str(h).strip() for h in hashtags) if t)
    return {"description": str(raw.get("description") or "").strip(),
            "caption": caption + (f"\n\n{tags}" if tags else "")}


def _seconds(value: Any) -> float:
    """Video length: 5 s if asked for (the video model's limit), otherwise 3.5 s."""
    try:
        return 5.0 if float(value) >= 4.5 else 3.5
    except (TypeError, ValueError):
        return 3.5


def _clean(raw: dict[str, Any]) -> dict[str, Any]:
    """Fill in missing fields and fix values a model got wrong, so the bot can rely on the shape."""
    text = lambda key: str(raw.get(key) or "").strip()  # noqa: E731
    action = text("action") if text("action") in ACTIONS else "chat"
    options = raw.get("options") if isinstance(raw.get("options"), list) else []
    hashtags = raw.get("hashtags") if isinstance(raw.get("hashtags"), list) else []
    turn = {
        "reply": text("reply"),
        "options": [str(o).strip()[:60] for o in options if str(o).strip()][:4],
        "brief": _clean_brief(raw.get("brief")),
        "action": action,
        "format": text("format") if text("format") in PRESETS else "",
        "image_prompt": text("image_prompt"),
        "caption": text("caption"),
        "hashtags": [str(t).strip() for t in hashtags if str(t).strip()],
        "video_prompt": text("video_prompt"),
        "video_seconds": _seconds(raw.get("video_seconds")),
        "edit_change": text("edit_change"),
        "edit_target": text("edit_target") if text("edit_target") in ("photo", "caption", "both") else "photo",
        "new_caption": text("new_caption"),
    }
    if action == "create" and not turn["image_prompt"]:
        turn["action"] = "chat"  # nothing to create from: keep talking
    if action == "edit" and not (turn["edit_change"] or turn["new_caption"]):
        turn["action"] = "chat"
    if not turn["reply"]:
        turn["reply"] = "👍" if turn["action"] != "chat" else ""
    return turn


NO_REPEAT = (
    "\n\nIMPORTANT NOW: your previous message already created the post, so the user's new message is NOT "
    "a confirmation. Do NOT set action \"create\". Answer with action \"chat\": reply to what they said and ask "
    "whether they want changes to the post or a new post."
)


def _just_created(history: list[dict[str, str]]) -> bool:
    """Was the assistant's previous turn a "create"? (Older history has only the note in the text.)"""
    for m in reversed(history[:-1]):
        if m["role"] == "model":
            return m.get("action") == "create" or "[Creating the " in m["text"] or "[Created the " in m["text"]
    return False


async def respond(cfg: Config, history: list[dict[str, str]], last: dict[str, Any] | None,
                  prefs: list[dict[str, str]], language: str | None = None,
                  posts: list[dict[str, Any]] | None = None,
                  brief: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """The assistant's next turn. `history` ends with the user's new message. Raises if no AI answers.

    A post is never created twice in a row: models tend to repeat their last action, so after a "create"
    another "create" is refused and the model is asked again for a normal reply.
    """
    system = _instructions(last, prefs, language, posts, brief)
    turn = await _respond(cfg, history, system)
    if turn["action"] == "create" and _just_created(history):
        log.info("Refused a repeated create; asking again")
        turn = await _respond(cfg, history, system + NO_REPEAT)
        if turn["action"] == "create":
            turn["action"], turn["options"] = "chat", []
            turn["reply"] = _post_is_ready(history[-1]["text"])
    return turn


async def _respond(cfg: Config, history: list[dict[str, str]], system: str) -> dict[str, Any]:
    ask_more = _ask_more(history[-1]["text"] if history else "")
    if cfg.gemini_api_key:
        if _gemini_slot(cfg):
            started = time.monotonic()
            try:
                turn = _clean(await _gemini(cfg, system, history))
                log.info("Gemini answered in %.1f s", time.monotonic() - started)
                turn["reply"] = turn["reply"] or ask_more
                return turn
            except Exception as exc:
                log.warning("Gemini failed after %.1f s, using the backup for this message: %r",
                            time.monotonic() - started, exc)
        else:
            log.info("Gemini's per-minute budget (%d) is used up, using the backup", cfg.gemini_rpm_budget)

    if cfg.ollama_cloud_model:
        started = time.monotonic()
        try:
            turn = _clean(await _ollama(cfg, system, history, cloud=True))
            if turn["reply"] or turn["action"] != "chat":
                log.info("Ollama cloud (%s) answered in %.1f s", cfg.ollama_cloud_model, time.monotonic() - started)
                turn["reply"] = turn["reply"] or ask_more
                return turn
            log.warning("Ollama cloud gave an empty answer, using the local AI")
        except Exception as exc:
            log.warning("Ollama cloud failed after %.1f s, using the local AI: %r", time.monotonic() - started, exc)

    raw = await _ollama(cfg, system, history)
    if not str(raw.get("reply") or "").strip():  # the small model sometimes answers "{}": ask once more, differently
        raw = await _ollama(cfg, system, history, temperature=1.0)
    turn = _clean(raw)
    turn["reply"] = turn["reply"] or ask_more
    return turn


def _post_is_ready(user_text: str) -> str:
    if any("\u0400" <= c <= "\u04ff" for c in user_text):
        return "Привет! 😊 Ваш пост уже готов, он выше. Хотите что-то в нём изменить или сделаем новый?"
    return "Hi! 😊 Your post is ready, just above. Would you like to change something in it, or shall we make a new one?"


def _ask_more(user_text: str) -> str:
    """A stand-in reply in the user's alphabet when the local AI wrote nothing."""
    if any("\u0400" <= c <= "\u04ff" for c in user_text):
        return "Расскажите, какой пост вы хотите: о чём он и где вы его опубликуете?"
    return "Tell me about the post you'd like: what is it about, and where will you post it?"
