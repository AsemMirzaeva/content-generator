"""Local AI (Ollama): image prompts and captions when the assistant didn't provide them, and warm-up."""

import json
import logging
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
        # Small models sometimes put the hashtags at the end of the caption too: keep them only once.
        lines = self.caption.strip().splitlines()
        while lines:
            words = lines[-1].split()
            while words and words[-1].startswith("#"):  # trailing hashtags, alone or after the text
                words.pop()
            if words:
                lines[-1] = " ".join(words)
                break
            lines.pop()
        tags = " ".join(t if t.startswith("#") else f"#{t}" for t in self.hashtags if t.strip())
        return f"{chr(10).join(lines).strip()}\n\n{tags}".strip()


# Keep the model in memory between messages: loading it again takes ~20 s on an 8 GB Mac.
KEEP_ALIVE = "30m"
# On the processor (in normal RAM): the graphics card is kept free for the videos.
ON_CPU = {"num_gpu": 0}


async def warm_up(cfg: Config) -> None:
    """Load the model at startup, so the first message gets a quick reply."""
    payload = {"model": cfg.ollama_model, "keep_alive": KEEP_ALIVE, "options": ON_CPU}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as session:
            async with session.post(f"{cfg.ollama_url}/api/generate", json=payload) as resp:
                resp.raise_for_status()
        log.info("Local AI (%s) is loaded", cfg.ollama_model)
    except Exception as exc:
        log.warning("Couldn't load the local AI at startup (is Ollama running?): %s", exc)


async def _ask_json(cfg: Config, prompt: str, schema: dict[str, Any] | str, temperature: float) -> Any:
    payload = {
        "model": cfg.ollama_model,
        "stream": False,
        "format": schema,
        "options": {"temperature": temperature, **ON_CPU},
        "keep_alive": KEEP_ALIVE,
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


async def plan_post(cfg: Config, idea: str, preset: Preset, details: list[dict[str, str]] | None = None) -> PostPlan:
    """New post: idea (+ the user's answers to our questions) -> English image prompt + caption.

    Raises on any failure.
    """
    answers = "".join(f"- {d['q']} {d['a']}\n" for d in details or [])
    prompt = (
        f"You help create a social media post for {preset.platform} ({preset.label}).\n"
        f"The user's idea: {idea}\n"
        + (f"The user's answers to our questions:\n{answers}" if answers else "")
        + "\nFollow EVERY concrete detail from the idea"
        + (" and the answers" if answers else "")
        + " exactly (people, objects, colors, place, style, mood). Don't add anything that contradicts them.\n\n"
        "Return JSON with:\n"
        f"- image_prompt: {IMAGE_RULES}\n"
        "- caption: a ready-to-post caption. If the user said anything about the caption (language, tone, "
        "length, emojis, what to mention), follow it; otherwise write it in the SAME LANGUAGE as the idea. "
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
