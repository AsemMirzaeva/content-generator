"""Real start pictures from Pexels (free stock photos, https://www.pexels.com/api/). The Pexels license allows
free use, also commercial, and changes; the API asks apps to credit Pexels and the photographers, so the bot
shows their names. Used only when PEXELS_API_KEY is set; without it, the start picture is drawn by the AI."""

import logging
from pathlib import Path
from typing import Any

import httpx

from app.config import Config

log = logging.getLogger(__name__)

SEARCH_URL = "https://api.pexels.com/v1/search"
COUNT = 4  # photos offered to pick from
TIMEOUT = 20  # seconds


def orientation(resolution: str) -> str:
    """Pexels' orientation filter for a video size like '480x832 (9:16)'."""
    w, h = (int(x) for x in resolution.split(" ")[0].split("x"))
    return "portrait" if h > w else "landscape" if w > h else "square"


def search(cfg: Config, query: str, resolution: str) -> list[dict[str, Any]]:
    """Up to COUNT photos for `query` in the video's orientation: [{"id", "preview", "full", "photographer",
    "page"}]. An empty list if there's no key, no result or Pexels fails (then the AI draws instead)."""
    if not cfg.pexels_api_key or not query.strip():
        return []
    try:
        resp = httpx.get(SEARCH_URL, headers={"Authorization": cfg.pexels_api_key}, timeout=TIMEOUT,
                         params={"query": query[:200], "orientation": orientation(resolution),
                                 "per_page": COUNT, "size": "medium"})
        resp.raise_for_status()
        photos = resp.json().get("photos") or []
    except Exception as exc:
        log.warning("Pexels search %r failed: %r", query, exc)
        return []
    found = [{"id": ph["id"], "preview": ph["src"]["large"], "full": ph["src"]["large2x"],
              "photographer": ph.get("photographer") or "", "page": ph.get("url") or ""}
             for ph in photos if ph.get("src", {}).get("large") and ph["src"].get("large2x")]
    log.info("Pexels %r: %s photo(s)", query, len(found))
    return found[:COUNT]


def download(url: str, dest: Path) -> Path:
    with httpx.stream("GET", url, timeout=60, follow_redirects=True) as resp:
        resp.raise_for_status()
        with dest.open("wb") as f:
            for chunk in resp.iter_bytes():
                f.write(chunk)
    return dest
