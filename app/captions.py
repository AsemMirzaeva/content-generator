"""Local AI (Ollama): image prompts, captions, edits, and understanding follow-up messages."""

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

import aiohttp

from app.config import Config
from app.presets import Preset

log = logging.getLogger(__name__)

PLATFORM_STYLE = {
    "Instagram": "Start with a hook line, then 2-4 short lines and a call to action. Give 5-10 hashtags.",
    "YouTube": "First line is a video title under 70 characters, then a 2-3 sentence description. Give 3-5 hashtags.",
    "Telegram": "Clear first line, short and friendly, line breaks are fine. Give 0-3 hashtags.",
}

POST_SCHEMA = {
    "type": "object",
    "properties": {
        "image_prompt": {"type": "string"},
        "caption": {"type": "string"},
        "hashtags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["image_prompt", "caption", "hashtags"],
}

INTENT_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": ["edit", "new_idea", "question", "full_quality"]},
        "target": {"type": "string", "enum": ["photo", "caption", "both"]},
        "change": {"type": "string"},
        "answer": {"type": "string"},
    },
    "required": ["intent", "target", "change", "answer"],
}

BOT_FACTS = (
    "What the bot can do: the user sends an idea in any language; the bot asks where it will be posted "
    "and makes an AI photo plus a ready caption with hashtags. Formats (6): Instagram post 1024×1024, "
    "Instagram Reel/Story 864×1536, YouTube thumbnail 1536×864, YouTube Shorts 864×1536, "
    "Telegram post 1536×864, Telegram story 864×1536. To change the last post, the user just writes "
    "what to change (for example \"make it brighter\"); only that part of the photo changes. "
    "Photos are sent compressed; the user can ask for the full-quality file. "
    "Captions are written in the user's language. "
    "It makes photos only; videos are not available yet."
)

IMAGE_RULES = (
    "a detailed description in ENGLISH of one photo for an image generator: subject, setting, "
    "lighting, mood, camera and style. No text, letters, logos or watermarks in the image."
)


@dataclass
class PostPlan:
    image_prompt: str
    caption: str
    hashtags: list[str]

    def caption_text(self) -> str:
        tags = " ".join(t if t.startswith("#") else f"#{t}" for t in self.hashtags if t.strip())
        return f"{self.caption.strip()}\n\n{tags}".strip()


async def _ask_json(cfg: Config, prompt: str, schema: dict[str, Any], temperature: float) -> dict[str, Any]:
    payload = {
        "model": cfg.ollama_model,
        "stream": False,
        "format": schema,
        "options": {"temperature": temperature},
        "messages": [{"role": "user", "content": prompt}],
    }
    timeout = aiohttp.ClientTimeout(total=240)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(f"{cfg.ollama_url}/api/chat", json=payload) as resp:
            resp.raise_for_status()
            data = await resp.json()
    return json.loads(data["message"]["content"])


def _to_plan(parsed: dict[str, Any]) -> PostPlan:
    return PostPlan(
        image_prompt=str(parsed["image_prompt"]).strip(),
        caption=str(parsed["caption"]).strip(),
        hashtags=[str(t).strip() for t in parsed.get("hashtags", [])],
    )


async def plan_post(cfg: Config, idea: str, preset: Preset) -> PostPlan:
    """New post: idea -> English image prompt + caption. Raises on any failure."""
    prompt = (
        f"You help create a social media post for {preset.platform} ({preset.label}).\n"
        f"The user's idea: {idea}\n\n"
        "Return JSON with:\n"
        f"- image_prompt: {IMAGE_RULES}\n"
        "- caption: a ready-to-post caption written in the SAME LANGUAGE as the user's idea. "
        f"{PLATFORM_STYLE[preset.platform]}\n"
        "- hashtags: the hashtags, each starting with #."
    )
    return _to_plan(await _ask_json(cfg, prompt, POST_SCHEMA, temperature=0.7))


CAPTION_SCHEMA = {
    "type": "object",
    "properties": {
        "caption": {"type": "string"},
        "hashtags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["caption", "hashtags"],
}


async def revise_caption(cfg: Config, last: dict[str, Any], change: str, preset: Preset) -> str:
    """Rewrite only the caption of the last post. Returns caption text with hashtags."""
    prompt = (
        f"Edit this caption for a {preset.platform} post ({preset.label}).\n"
        f"Current caption:\n{last.get('caption', '')}\n\n"
        f"Requested change: {change}\n\n"
        "Apply ONLY the requested change and keep the rest of the caption as it is. "
        "Keep the SAME LANGUAGE as the current caption.\n"
        "Return JSON with caption (without hashtags) and hashtags (each starting with #)."
    )
    parsed = await _ask_json(cfg, prompt, CAPTION_SCHEMA, temperature=0.4)
    plan = PostPlan(image_prompt="", caption=str(parsed["caption"]),
                    hashtags=[str(t).strip() for t in parsed.get("hashtags", [])])
    return plan.caption_text()


EDIT_SCHEMA = {
    "type": "object",
    "properties": {
        "target": {"type": "string", "enum": ["photo", "caption"]},
        "change": {"type": "string"},
    },
    "required": ["target", "change"],
}


async def to_edit(cfg: Config, last: dict[str, Any], message: str) -> dict[str, str]:
    """The user said this message IS an edit: turn it into an English instruction and a target."""
    prompt = (
        f'A user wrote this request to change their photo or its caption: "{message}"\n\n'
        'Return JSON with:\n'
        '- "change": the same request translated into a short, direct ENGLISH command. '
        "Keep its meaning exactly; do not add anything.\n"
        '- "target": "caption" if the request is about the text, caption or hashtags; otherwise "photo".\n\n'
        "Examples:\n"
        '"сделай чашку красной" -> change: "Make the cup red", target: photo\n'
        '"убери девушку" -> change: "Remove the girl", target: photo\n'
        '"короче подпись" -> change: "Make the caption shorter", target: caption'
    )
    parsed = await _ask_json(cfg, prompt, EDIT_SCHEMA, temperature=0.1)
    target = str(parsed.get("target", "photo"))
    return {
        "change": str(parsed.get("change", "")).strip() or message,
        "target": target if target in ("photo", "caption") else "photo",
    }


async def understand(cfg: Config, last: dict[str, Any], message: str) -> dict[str, str]:
    """Decide whether a message changes the last post, starts a new one, or asks something."""
    prompt = (
        "You are the assistant inside a Telegram bot that makes social media posts.\n"
        f"{BOT_FACTS}\n\n"
        "The user's LAST post:\n"
        f"- idea: {last['idea']}\n"
        f"- image: {last['image_prompt']}\n"
        f"- caption: {last.get('caption', '')}\n\n"
        f'The user just wrote: "{message}"\n\n'
        "Choose ONE intent:\n"
        '- "edit": they want the last post changed, or they complain about or comment on its image or caption. '
        'Put a short ENGLISH instruction of what to change in "change", written as a direct command '
        '(for example "Make the table bigger"). Set "target" to "photo", "caption" or "both".\n'
        '- "full_quality": they ask for the full-quality / original file of the last photo.\n'
        '- "new_idea": they describe a scene or topic for a new, different post.\n'
        '- "question": they ask about the bot itself (what it can do, formats, how to use it, languages). '
        'Answer it in "answer" using ONLY the facts above, in the same language as their message.\n\n'
        "Examples:\n"
        '"why on awful desk?" -> edit, target: photo, change: "Replace the desk with a nicer, more attractive table"\n'
        '"make it brighter" -> edit, target: photo, change: "Make the photo brighter"\n'
        '"shorter caption please" -> edit, target: caption, change: "Make the caption shorter"\n'
        '"add a cat and mention it in the text" -> edit, target: both, change: "Add a cat sitting next to the cup"\n'
        '"send it in full quality" -> full_quality\n'
        '"пришли оригинал файлом" -> full_quality\n'
        '"Mountains of Uzbekistan at sunset" -> new_idea\n'
        '"a cat sleeping on a laptop" -> new_idea\n'
        '"how many formats can you make?" -> question\n'
        '"can you write in Uzbek?" -> question\n\n'
        'Fill only the field for the chosen intent; use an empty string for the other one.'
    )
    parsed = await _ask_json(cfg, prompt, INTENT_SCHEMA, temperature=0.1)
    intent = str(parsed.get("intent", "new_idea"))
    target = str(parsed.get("target", "photo"))
    change = str(parsed.get("change", "")).strip()
    answer = str(parsed.get("answer", "")).strip()
    if intent == "question" and not answer:
        # Small models sometimes put the answer in the wrong field, prefixed with "answer:".
        answer, change = re.sub(r"^\s*answer\s*:\s*", "", change, flags=re.IGNORECASE), ""
    if target not in ("photo", "caption", "both"):
        target = "photo"
    return {"intent": intent, "target": target, "change": change, "answer": answer}
