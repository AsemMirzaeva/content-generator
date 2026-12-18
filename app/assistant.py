"""The assistant the user talks to: finds out what they want, confirms, then hands over a ready post plan.

Gemini (Google AI Studio API) when GEMINI_API_KEY is set; the local AI (Ollama) otherwise, or when
Gemini fails (no network, daily free limit reached…). Both get the same instructions and history.
"""

import asyncio
import json
import logging
import time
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
- Keep a running list of everything chosen for THIS post in "brief", and return the WHOLE list every time \
(not only what changed). Each item: key (one of: format, subject, people, place, style, mood, colors, \
caption_tone, caption_language, extras, avoid), label (a short name in the user's language, like "Style"), \
value (short, in the user's language; for format, the format's name like "Instagram post"). \
Only what the user said or agreed to; a new post starts with an empty brief.
- Before confirming, ask once whether they have any other preferences (for example colors, something to avoid, \
emojis, the caption's language or length), with an option like "No, that's all" in their language.
- When you know enough, ask the user to confirm in one short sentence (their choices are shown to them \
as a list under your message, so don't repeat them all). Put a confirm option first in "options" \
(like "✅ Create" in their language) and a "✏️ Change something" option.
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
video_prompt: ONLY for ig_reel and yt_short: one ENGLISH sentence on how the scene in the photo could move \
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

VIDEOS: the bot always makes the photo first. For Instagram Reels and YouTube Shorts it then offers to turn \
the photo into a short video (the photo comes to life); for other formats only if the user asks. If the user \
asks for a video before the post exists, say the photo comes first and the video is offered right after it.
When the user says yes to the video offer, or asks for a video of the last photo, DON'T make it straight away. \
Like for the photo, ask ONE short question at a time (action "chat") with options, always including \
"🎲 You decide". Write the questions, options and brief in the user's language (translate the examples below):
1. What should move or happen: suggest 2-3 ideas that fit THIS photo (see LAST POST). For a girl eating a \
cookie, for example: "She takes a bite and smiles", "Her hair sways, she blinks", "Steam rises from the plate".
2. The camera: "Still", "Slow zoom in", "Slow pan", "Circle around".
3. The pace and length: "Calm, 3 s", "Calm, 5 s", "Lively, 3 s", "Lively, 5 s".
Skip what they already said; if they say "you decide", decide yourself and go on. The video's brief has ONLY \
the keys motion, camera and video_length (not the photo's format or style). Then ask them to confirm, with "✅ Create video" first in options and \
"✏️ Change something". Only after they confirm set action "video" with video_prompt (one ENGLISH sentence: \
what moves and how, the camera, and the pace, e.g. "calm, slow motion" or "lively, energetic motion") and video_seconds (3 or 5; 3 if not chosen).
A video is 3-5 seconds made from the photo: things in it move, but no new scenes, no text and no sound.
The bot can't make several photos in one post, or text inside the image. Say so if asked.

Answer with JSON only. "language", "reply" (your message to the user) and "action" are ALWAYS required; \
include only the other fields you need: a question needs just \
{"language": "...", "reply": "...", "options": [...], "brief": [{"key": "...", "label": "...", "value": "..."}], "action": "chat"}; \
add format, image_prompt, caption, hashtags (and video_prompt for ig_reel and yt_short) for "create"; edit_change, edit_target and new_caption for "edit"; video_prompt and video_seconds for "video"."""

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


def _instructions(last: dict[str, Any] | None, prefs: list[dict[str, str]]) -> str:
    text = INSTRUCTIONS + "\n\nSAVED PREFERENCES (only if the user asks for them): " + (f"\n{_lines(prefs)}" if prefs else "none yet.")
    if not last:
        return text + "\n\nLAST POST: none yet."
    preset = PRESETS.get(last.get("preset", ""))
    return (
        text + "\n\nLAST POST (already sent; only if the user refers to it):\n"
        f"- format: {preset.label if preset else last.get('preset')}\n"
        + (f"{_lines(last['brief'])}\n" if last.get("brief") else "")
        + f"- photo: {last.get('image_prompt', '')}\n"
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


GEMINI_TIMEOUT = 15  # seconds; after that the local AI answers instead
GEMINI_HEDGE_AFTER = 2.5  # seconds; Gemini usually answers in 1-2 s but sometimes stalls for 5+
_session: aiohttp.ClientSession | None = None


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
    return json.loads("".join(p.get("text", "") for p in parts if not p.get("thought")))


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
        if not done:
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


async def _ollama(cfg: Config, system: str, history: list[dict[str, str]], temperature: float = 0.5) -> dict[str, Any]:
    payload = {
        "model": cfg.ollama_model,
        "stream": False,
        "format": "json",  # a strict schema makes the small model leave fields empty
        "keep_alive": "30m",
        "options": {"temperature": temperature},
        # The recent part of the conversation only: the small model is slow and has a short memory (4096 tokens).
        "messages": [{"role": "system", "content": system}]
        + [{"role": "assistant" if m["role"] == "model" else "user", "content": m["text"]}
           for m in history[-OLLAMA_HISTORY:]],
    }
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=240)) as session:
        async with session.post(f"{cfg.ollama_url}/api/chat", json=payload) as resp:
            resp.raise_for_status()
            data = await resp.json()
    return json.loads(data["message"]["content"])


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
                  prefs: list[dict[str, str]]) -> dict[str, Any]:
    """The assistant's next turn. `history` ends with the user's new message. Raises if no AI answers.

    A post is never created twice in a row: models tend to repeat their last action, so after a "create"
    another "create" is refused and the model is asked again for a normal reply.
    """
    turn = await _respond(cfg, history, _instructions(last, prefs))
    if turn["action"] == "create" and _just_created(history):
        log.info("Refused a repeated create; asking again")
        turn = await _respond(cfg, history, _instructions(last, prefs) + NO_REPEAT)
        if turn["action"] == "create":
            turn["action"], turn["options"] = "chat", []
            turn["reply"] = _post_is_ready(history[-1]["text"])
    return turn


async def _respond(cfg: Config, history: list[dict[str, str]], system: str) -> dict[str, Any]:
    if cfg.gemini_api_key:
        started = time.monotonic()
        try:
            turn = _clean(await _gemini(cfg, system, history))
            log.info("Gemini answered in %.1f s", time.monotonic() - started)
            turn["reply"] = turn["reply"] or _ask_more(history[-1]["text"] if history else "")
            return turn
        except Exception as exc:
            log.warning("Gemini failed after %.1f s, using the local AI for this message: %r",
                        time.monotonic() - started, exc)
    raw = await _ollama(cfg, system, history)
    if not str(raw.get("reply") or "").strip():  # the small model sometimes answers "{}": ask once more, differently
        raw = await _ollama(cfg, system, history, temperature=1.0)
    turn = _clean(raw)
    turn["reply"] = turn["reply"] or _ask_more(history[-1]["text"] if history else "")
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
