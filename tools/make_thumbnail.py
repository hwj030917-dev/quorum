#!/usr/bin/env python3
"""Compose docs/thumbnail.png (1600×900) from the overview screenshot + typography."""
from __future__ import annotations

import os

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOT = os.path.join(ROOT, "docs", "screenshots", "02-overview-recommendation.png")
OUT = os.path.join(ROOT, "docs", "thumbnail.png")
import matplotlib  # noqa: E402

FONT_DIR = os.path.join(os.path.dirname(matplotlib.__file__), "mpl-data", "fonts", "ttf")


def font(name, size):
    return ImageFont.truetype(os.path.join(FONT_DIR, name), size)


W, H = 1600, 900
im = Image.open(SHOT).convert("RGB")
sw, sh = im.size
# take a 16:9 crop from the top of the screenshot
crop_h = int(sw * H / W)
bg = im.crop((0, 0, sw, min(sh, crop_h))).resize((W, H), Image.LANCZOS)

# darken the whole screenshot
veil = Image.new("RGB", (W, H), (8, 14, 26))
bg = Image.blend(bg, veil, 0.72)

# left gradient so the title is readable
grad = Image.new("L", (W, 1))
for x in range(W):
    v = 252 if x < 640 else max(0, int(252 - (x - 640) * 1.05))
    grad.putpixel((x, 0), v)
mask = grad.resize((W, H))
panel = Image.new("RGB", (W, H), (9, 15, 28))
bg = Image.composite(panel, bg, mask)

d = ImageDraw.Draw(bg)
gold, ink, muted = (224, 184, 76), (233, 238, 247), (140, 160, 190)

# brand mark
d.rounded_rectangle((70, 120, 134, 184), radius=14, fill=gold)
d.text((84, 126), "Q", font=font("DejaVuSerif-Bold.ttf", 46), fill=(10, 17, 32))

d.text((158, 128), "QUORUM", font=font("DejaVuSerif-Bold.ttf", 58), fill=ink)
d.text((72, 226), "The autonomous tender evaluation board", font=font("DejaVuSerif.ttf", 44), fill=gold)
d.text((72, 292), "Five independent agents. One audited scorecard.", font=font("DejaVuSans.ttf", 25), fill=muted)
d.text((72, 326), "Zero unchecked citations.", font=font("DejaVuSans.ttf", 25), fill=muted)

bullets = [
    ("Guard", "hidden instructions quarantined before any agent reads the bid"),
    ("Evidence", "every claim carries a verbatim, machine-verified quote"),
    ("Deterministic", "price totals, bid security % and the scorecard are computed, not guessed"),
    ("Challenge", "a red-team examiner attacks the draft; revisions need a verified quote"),
    ("Human gate", "the recommendation is sealed only by a named approver"),
]
y = 400
for head, body in bullets:
    d.ellipse((74, y + 9, 86, y + 21), fill=gold)
    d.text((100, y), head, font=font("DejaVuSans-Bold.ttf", 21), fill=ink)
    d.text((100 + 12 + int(d.textlength(head, font=font("DejaVuSans-Bold.ttf", 21))), y), " — " + body,
           font=font("DejaVuSans.ttf", 20), fill=muted)
    y += 40

# benchmark strip
d.rounded_rectangle((72, 640, 900, 720), radius=14, fill=(14, 24, 44), outline=(44, 66, 102), width=2)
d.text((94, 652), "Benchmark · 4 tenders · 13 bids · 57 mandatory gates · live Adaption models", font=font("DejaVuSans-Bold.ttf", 19), fill=ink)
d.text((94, 682), "gates 65/65 · hidden attacks flagged 4/4 · quotes verified 221/221 · winner 4/4", font=font("DejaVuSans.ttf", 19), fill=muted)

# bottom tags
tags = ["multi-agent", "prompt-injection defence", "SQLite checkpoints", "human-in-the-loop", "Python stdlib", "Zyrelyx Global AI Hackathon"]
x = 72
for t in tags:
    tw = int(d.textlength(t, font=font("DejaVuSans.ttf", 17))) + 28
    d.rounded_rectangle((x, 790, x + tw, 824), radius=17, fill=(13, 22, 40), outline=(44, 66, 102), width=1)
    d.text((x + 14, 797), t, font=font("DejaVuSans.ttf", 17), fill=gold)
    x += tw + 10

bg.save(OUT, optimize=True)
print("wrote", OUT, bg.size)
