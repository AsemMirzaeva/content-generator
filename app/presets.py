"""Where the post will go: platform, label and the image size to generate.

Resolutions must match the options offered by the Z-Image Turbo Space exactly.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Preset:
    key: str
    label: str
    platform: str  # "Instagram" | "YouTube" | "Telegram"
    resolution: str
    video: bool = False  # a video format: after the photo, the bot offers to turn it into a video

    @property
    def size(self) -> str:
        return self.resolution.split(" ")[0].replace("x", "×")


PRESETS: dict[str, Preset] = {
    p.key: p
    for p in [
        Preset("ig_post", "Instagram post", "Instagram", "1024x1024 ( 1:1 )"),
        Preset("ig_reel", "Instagram Reel / Story", "Instagram", "864x1536 ( 9:16 )", video=True),
        Preset("yt_thumb", "YouTube thumbnail", "YouTube", "1536x864 ( 16:9 )"),
        Preset("yt_short", "YouTube Shorts", "YouTube", "864x1536 ( 9:16 )", video=True),
        Preset("tg_post", "Telegram post", "Telegram", "1536x864 ( 16:9 )"),
        Preset("tg_story", "Telegram story", "Telegram", "864x1536 ( 9:16 )"),
    ]
}

