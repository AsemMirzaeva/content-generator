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
        Preset("tg_story", "Telegram story", "Telegram", "864x1536 ( 9:16 )", video=True),
    ]
}

# What the New post buttons choose: platform -> (photo format, video format).
CHOICES: dict[str, tuple[str, str]] = {
    "ig": ("ig_post", "ig_reel"),
    "yt": ("yt_thumb", "yt_short"),
    "tg": ("tg_post", "tg_story"),
}
PLATFORM_BUTTONS = {"ig": "📷 Instagram", "yt": "▶️ YouTube", "tg": "✈️ Telegram"}



# Video sizes the user can choose: key -> (button label, the generator's resolution). The photo is MADE in the
# chosen size (these are sizes the photo generator offers), so nothing is cut off.
VIDEO_SIZES: dict[str, tuple[str, str]] = {
    "916": ("📱 9:16", "864x1536 ( 9:16 )"),
    "11": ("⬛ 1:1", "1024x1024 ( 1:1 )"),
    "34": ("🖼 3:4", "1104x1472 ( 3:4 )"),
    "169": ("🖥 16:9", "1536x864 ( 16:9 )"),
}


def resolution_of(post: dict) -> str:
    """The post's size: the one the user chose, else its format's."""
    preset = PRESETS.get(post.get("preset", "")) or PRESETS["ig_post"]
    return post.get("resolution") or preset.resolution


def size_label(resolution: str) -> str:
    """'864x1536 ( 9:16 )' -> '9:16 · 864×1536'."""
    wh, _, ratio = resolution.partition(" ")
    return f"{ratio.strip(' ()')} · {wh.replace('x', '×')}" if ratio else wh.replace("x", "×")

# Sizes the photo generator offers, used to keep an uploaded photo's own shape (nearest match, tiny crop).
SHAPES = ["1024x1024 ( 1:1 )", "1152x896 ( 9:7 )", "896x1152 ( 7:9 )", "1152x864 ( 4:3 )", "864x1152 ( 3:4 )",
          "1248x832 ( 3:2 )", "832x1248 ( 2:3 )", "1536x864 ( 16:9 )", "864x1536 ( 9:16 )"]


def nearest_shape(width: int, height: int) -> str:
    """The generator size whose shape is closest to width x height."""
    import math
    def ratio(res: str) -> float:
        w, h = res.split(" ")[0].split("x")
        return int(w) / int(h)
    return min(SHAPES, key=lambda r: abs(math.log(ratio(r) / (width / height))))