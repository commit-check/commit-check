"""Finish the recording: a title in the window bar, transparent round corners.

Usage: python assets/demo_frame.py IN.gif OUT.gif

Needs Pillow and the JetBrains Mono font. VHS can only fill the corners with a
color, which shows as a dark square around the window on GitHub's light page.
"""

import sys

from PIL import GifImagePlugin, Image, ImageChops, ImageDraw, ImageFont

TITLE = "~/app · commit-msg hook"
TITLE_COLOR = (143, 163, 177)
FONT = "JetBrainsMono-Regular.ttf"
BAR_HEIGHT = 48  # WindowBarSize in demo.tape
RADIUS = 20
# The palette VHS writes keeps its last entry for transparency. Working on the
# palette indexes leaves every other color, and the file size, as recorded.
TRANSPARENT = 255


def corner_mask(size: tuple[int, int]) -> Image.Image:
    """Return a mask of the pixels outside the rounded window."""
    width, height = size
    window = Image.new("L", (width * 4, height * 4), 0)
    ImageDraw.Draw(window).rounded_rectangle(
        (0, 0, width * 4 - 1, height * 4 - 1), RADIUS * 4, fill=255
    )
    window = window.resize(size, Image.Resampling.LANCZOS)
    return window.point([255] * 128 + [0] * 128)


def title_layer(frame: Image.Image) -> tuple[Image.Image, Image.Image]:
    """Return the title as palette indexes of *frame*, and a mask of its letters."""
    size = (frame.width, BAR_HEIGHT)
    background = frame.convert("RGB").getpixel((frame.width // 2, BAR_HEIGHT // 2))
    bar = Image.new("RGB", size, background)
    ImageDraw.Draw(bar).text(
        (frame.width // 2, BAR_HEIGHT // 2),
        TITLE,
        TITLE_COLOR,
        ImageFont.truetype(FONT, 22),
        "mm",
    )
    drawn = bar.quantize(palette=frame, dither=Image.Dither.NONE)
    indexes = Image.frombytes("L", size, drawn.tobytes())
    empty = indexes.getpixel((0, 0))
    return indexes, indexes.point([0 if v == empty else 255 for v in range(256)])


def main(source: str, target: str) -> None:
    """Write *source* to *target* with the title and the corners."""
    GifImagePlugin.LOADING_STRATEGY = (
        GifImagePlugin.LoadingStrategy.RGB_AFTER_DIFFERENT_PALETTE_ONLY
    )
    frames: list[Image.Image] = []
    durations: list[int] = []
    previous = None
    with Image.open(source) as recording:
        recording.load()
        palette = recording.getpalette()
        corners = corner_mask(recording.size)
        title, letters = title_layer(recording.copy())
        for index in range(recording.n_frames):
            recording.seek(index)
            recording.load()
            pixels = Image.frombytes("L", recording.size, recording.tobytes())
            if previous and not ImageChops.difference(pixels, previous).getbbox():
                durations[-1] += recording.info["duration"]
                continue
            previous = pixels.copy()
            pixels.paste(title, (0, 0), letters)
            pixels.paste(TRANSPARENT, mask=corners)
            frame = Image.frombytes("P", pixels.size, pixels.tobytes())
            frame.putpalette(palette)
            frames.append(frame)
            durations.append(recording.info["duration"])
    frames[0].save(
        target,
        save_all=True,
        append_images=frames[1:],
        duration=durations,
        loop=0,
        transparency=TRANSPARENT,
        disposal=1,
        optimize=False,
    )


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
