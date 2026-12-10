#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageSequence


ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "docs" / "screenshots"
FIGURES = ROOT / "docs" / "figures"
SOURCE_GIF = FIGURES / "source" / "a2ui-editor.gif"


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    path = "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf"
    return ImageFont.truetype(path, size)


def rounded_chip(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    fill: tuple[int, int, int],
    text_fill: tuple[int, int, int],
    size: int = 18,
    bold: bool = False,
    padding: tuple[int, int] = (14, 8),
) -> None:
    x, y = xy
    f = font(size, bold)
    w = draw.textlength(text, font=f)
    left, top, right, bottom = x, y, x + w + padding[0] * 2, y + size + padding[1] * 2
    draw.rounded_rectangle((left, top, right, bottom), radius=10, fill=fill)
    draw.text((left + padding[0], top + padding[1]), text, font=f, fill=text_fill)


def draw_label(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    size: int,
    fill: tuple[int, int, int],
    bold: bool = False,
) -> None:
    draw.text(xy, text, font=font(size, bold), fill=fill)


def build_hero() -> None:
    source = Image.open(SOURCE_GIF)
    shots = [
        Image.open(SHOTS / name).convert("RGB").resize((210, 470), Image.Resampling.LANCZOS)
        for name in (
            "01_shell.png",
            "02_dir_detail.png",
            "08_approval_l2.png",
            "10_token_ledger.png",
            "13_model_outage.png",
        )
    ]

    frames = []
    frame_index = 0
    selected = 0
    for frame in ImageSequence.Iterator(source):
        if frame_index < 40:
            frame_index += 1
            continue
        if selected >= 80:
            break

        canvas = Image.new("RGB", (1000, 563), (10, 12, 17))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle((0, 0, 999, 562), outline=(38, 43, 55), width=1)
        draw_label(draw, (310, 24), "A2UI 1.0 vs A2UILite", 34, (240, 244, 252), True)
        draw_label(draw, (365, 72), "Same protocol. Real phone app.", 18, (154, 165, 184))

        draw_label(draw, (42, 116), "A2UI 1.0", 20, (255, 184, 80), True)
        draw_label(draw, (42, 146), "generated component surface", 16, (154, 165, 184))
        upstream = frame.convert("RGB").resize((440, 242), Image.Resampling.LANCZOS)
        canvas.paste(upstream, (42, 182))
        draw.rectangle((41, 181, 483, 425), outline=(52, 60, 74), width=1)

        draw_label(draw, (756, 46), "A2UILite", 20, (88, 218, 164), True)
        draw_label(draw, (738, 76), "native phone app", 16, (154, 165, 184))
        position = selected // 16
        local = selected % 16
        if local < 4 and position > 0:
            shot = Image.blend(shots[position - 1], shots[position], local / 4)
        else:
            shot = shots[position]
        canvas.paste(shot, (756, 110))
        draw.rectangle((755, 109, 967, 581), outline=(52, 60, 74), width=1)

        draw.line((700, 120, 700, 540), fill=(35, 40, 51), width=1)
        rounded_chip(draw, (42, 454), "0 full-tree swaps", (21, 27, 37), (248, 202, 104), 16)
        rounded_chip(draw, (42, 496), "0 late reflow", (21, 27, 37), (248, 202, 104), 16)
        rounded_chip(draw, (42, 538), "60 fps @ 30k nodes", (21, 27, 37), (248, 202, 104), 16)

        frames.append(canvas)
        selected += 1
        frame_index += 1

    FIGURES.mkdir(parents=True, exist_ok=True)
    frames[0].save(
        FIGURES / "a2ui-vs-a2uilite.gif",
        save_all=True,
        append_images=frames[1:],
        duration=50,
        loop=0,
        optimize=True,
    )


def build_token_figure() -> None:
    canvas = Image.new("RGB", (1200, 600), (10, 12, 17))
    draw = ImageDraw.Draw(canvas)
    draw_label(draw, (80, 52), "Fixed vocabulary beats chat prose", 36, (240, 244, 252), True)
    draw_label(draw, (80, 106), "Median completion tokens, same information", 20, (154, 165, 184))

    chat_value = 192
    lite_value = 71
    max_value = 192
    bar_x = 260
    bar_max = 820
    chat_width = int(bar_max * chat_value / max_value)
    lite_width = int(bar_max * lite_value / max_value)

    draw_label(draw, (80, 190), "Chat prose", 24, (240, 244, 252), True)
    draw.rounded_rectangle((bar_x, 180, bar_x + chat_width, 236), radius=12, fill=(248, 202, 104))
    draw_label(draw, (bar_x + chat_width + 24, 194), "192", 28, (248, 202, 104), True)

    draw_label(draw, (80, 320), "A2UILite", 24, (240, 244, 252), True)
    draw.rounded_rectangle((bar_x, 310, bar_x + lite_width, 366), radius=12, fill=(88, 218, 164))
    draw_label(draw, (bar_x + lite_width + 24, 324), "71", 28, (88, 218, 164), True)

    rounded_chip(draw, (80, 442), "63% fewer completion tokens", (18, 26, 25), (88, 218, 164), 24, True, (20, 12))
    draw_label(draw, (80, 536), "reports/token_ledger_20261202_122150.json", 16, (119, 130, 149))

    canvas.save(FIGURES / "token-ledger.png")


def build_boundary_figure() -> None:
    canvas = Image.new("RGB", (1200, 740), (10, 12, 17))
    draw = ImageDraw.Draw(canvas)
    draw_label(draw, (80, 40), "Boundary probes", 36, (240, 244, 252), True)
    draw_label(draw, (80, 92), "What happens when the phone, network, or model breaks", 20, (154, 165, 184))

    panels = [
        ("07_resumed_pots.png", "Resume after kill -9", (88, 218, 164)),
        ("13_model_outage.png", "Model outage", (248, 202, 104)),
        ("08_approval_l2.png", "L2 approval", (141, 160, 242)),
        ("06_perf_scroll.png", "30k-node scroll", (244, 114, 182)),
    ]
    for i, (name, caption, accent) in enumerate(panels):
        x = 80 + i * 280
        shot = Image.open(SHOTS / name).convert("RGB").resize((220, 492), Image.Resampling.LANCZOS)
        canvas.paste(shot, (x, 140))
        draw.rectangle((x - 1, 139, x + 220, 633), outline=(52, 60, 74), width=1)
        draw.rounded_rectangle((x, 634, x + 220, 638), radius=2, fill=accent)
        draw_label(draw, (x, 664), caption, 20, (240, 244, 252), True)

    canvas.save(FIGURES / "boundary-probes.png")


if __name__ == "__main__":
    build_hero()
    build_token_figure()
    build_boundary_figure()
