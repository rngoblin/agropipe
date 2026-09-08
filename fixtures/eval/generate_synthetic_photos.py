"""Generate deterministic, sanitized JPEG evidence for the live golden suite.

The repository's historical ``fixtures/photos/*.jpg`` files are intentional
empty placeholders used by hermetic recorded-response tests.  A live vision
provider needs real image bytes and, because the grain and silage scenarios
assert mutually exclusive maturity observations, each scenario needs its own
evidence set.  These diagrams contain no client or personal data.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parent / "photos"
SIZE = (1200, 800)
BG = "#f6f1e7"
INK = "#1e2a23"
GREEN = "#477a45"
DRY = "#b58b45"
CREAM = "#f2cf76"
RED = "#a53d38"


def font(size: int):
    return ImageFont.load_default(size=size)


def base(title: str, subtitle: str) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    image = Image.new("RGB", SIZE, BG)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 1200, 92), fill="#213b2d")
    draw.text((36, 18), title, fill="white", font=font(34))
    draw.text((38, 58), subtitle, fill="#d6e3d4", font=font(18))
    draw.rounded_rectangle((28, 730, 1172, 778), radius=12, fill="#f4d7d4")
    draw.text(
        (48, 742),
        "SYNTHETIC GOLDEN FIXTURE - NOT CLIENT DATA - CONTROLLED EVALUATION ONLY",
        fill=RED,
        font=font(21),
    )
    return image, draw


def facts(draw: ImageDraw.ImageDraw, rows: list[str], *, x: int = 655, y: int = 135):
    draw.rounded_rectangle((x - 20, y - 22, 1160, 680), radius=18, fill="#fffdf8", outline="#b8b3a8", width=3)
    draw.text((x, y), "OBSERVED / PROVIDED", fill="#213b2d", font=font(25))
    yy = y + 48
    for row in rows:
        draw.ellipse((x, yy + 7, x + 10, yy + 17), fill=GREEN)
        draw.multiline_text((x + 22, yy), row, fill=INK, font=font(21), spacing=5)
        yy += 57 + 24 * row.count("\n")


def plant(draw: ImageDraw.ImageDraw, *, green: bool, count: int = 4):
    color = GREEN if green else DRY
    for index in range(count):
        x = 90 + index * 125
        draw.line((x, 650, x + 18, 190), fill=color, width=13)
        for y, direction in ((300, -1), (385, 1), (470, -1), (555, 1)):
            draw.polygon(
                [(x + 12, y), (x + direction * 100, y - 45), (x + direction * 28, y + 12)],
                fill=color,
            )
        draw.ellipse((x - 4, 345, x + 46, 485), fill="#d4ae4e" if green else "#c8963f", outline=INK, width=3)
    draw.line((52, 652, 585, 652), fill="#765632", width=8)


def ear(draw: ImageDraw.ImageDraw, *, milk_line: bool):
    draw.rounded_rectangle((105, 180, 515, 620), radius=130, fill="#e9b94c", outline="#6e4d20", width=6)
    for row in range(12):
        for col in range(8):
            x = 138 + col * 47 + (row % 2) * 7
            y = 205 + row * 32
            draw.ellipse((x, y, x + 31, y + 25), fill="#f4ce66", outline="#9b6d28", width=2)
    if milk_line:
        draw.line((124, 395, 500, 395), fill="white", width=14)
        draw.text((182, 410), "MILK LINE ~50%", fill=INK, font=font(24))
        draw.text((155, 565), "BLACK LAYER ABSENT", fill=RED, font=font(22))
    else:
        draw.rectangle((123, 560, 500, 581), fill="#27231f")
        draw.text((155, 595), "BLACK LAYER VISIBLE", fill=INK, font=font(22))
        draw.text((184, 145), "MILK LINE ABSENT", fill=INK, font=font(22))


def save(relative: str, image: Image.Image) -> None:
    path = ROOT / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(
        path,
        format="JPEG",
        quality=90,
        optimize=False,
        progressive=False,
        subsampling=2,
        exif=b"",
    )
    payload = path.read_bytes()
    if not payload.startswith(b"\xff\xd8") or not payload.endswith(b"\xff\xd9"):
        raise RuntimeError(f"invalid JPEG generated: {path}")
    if b"Exif\x00\x00" in payload:
        raise RuntimeError(f"EXIF marker present: {path}")


def smoke() -> None:
    image, draw = base("CONNECTIVITY SMOKE", "One synthetic technical card; no field observations")
    draw.rounded_rectangle((90, 165, 555, 625), radius=24, fill="#fffdf8", outline="#b8b3a8", width=3)
    draw.text((145, 225), "CROP: MAIZE", fill=INK, font=font(35))
    draw.text((145, 305), "SURVEY: 2026-09-09", fill=INK, font=font(27))
    draw.text((145, 370), "TARGET: GRAIN", fill=INK, font=font(30))
    draw.line((130, 450, 515, 450), fill="#b8b3a8", width=3)
    draw.multiline_text((145, 485), "NO FIELD / REGION / GPS\nNO LAB DATA / SOWING DATE", fill=RED, font=font(22), spacing=12)
    facts(draw, ["Technical card only", "Image proves no field traits", "Missing values stay unknown"])
    save("smoke/paper.jpg", image)


def maize_set(kind: str, *, green: bool, survey: str, target: str, cultivar: str | None) -> None:
    image, draw = base(f"MAIZE {kind.upper()} - PAPER", "Synthetic case identity card")
    draw.rounded_rectangle((75, 160, 575, 640), radius=22, fill="#fffdf8", outline="#b8b3a8", width=3)
    rows = [f"CROP: MAIZE", f"SURVEY: {survey}", f"TARGET: {target}"]
    if cultivar:
        rows.append(f"CULTIVAR: {cultivar}")
    else:
        rows.append("CULTIVAR: NOT PROVIDED")
    draw.multiline_text((115, 210), "\n\n".join(rows), fill=INK, font=font(28), spacing=12)
    facts(draw, ["Farm / field / region absent", "No GPS or laboratory result", "One density point only"])
    save(f"{kind}/paper.jpg", image)

    image, draw = base(f"MAIZE {kind.upper()} - FIELD", "Synthetic overview of the observed stand")
    plant(draw, green=green)
    facts(draw, [
        "Closed canopy; no lodging",
        "Lower leaves GREEN; active fill" if green else "Lower leaves yellow-brown",
        "Stems flexible; no cracking" if green else "Dry husks; stems crack on bend",
        "Distribution view is partial",
    ])
    save(f"{kind}/field.jpg", image)

    image, draw = base(f"MAIZE {kind.upper()} - ROW", "Synthetic row-level observation")
    plant(draw, green=green, count=4)
    draw.line((72, 685, 565, 685), fill="#315987", width=5)
    draw.text((220, 660), "4 m ROW", fill="#315987", font=font(22))
    facts(draw, [
        "Observed row segment: 4 m",
        "No lodging or broken plants",
        "Green lower tier" if green else "Dry lower tier and husks",
        "Not representative of full field",
    ])
    save(f"{kind}/row.jpg", image)

    image, draw = base(f"MAIZE {kind.upper()} - KERNEL SPLIT", "Synthetic maturity close-up")
    ear(draw, milk_line=green)
    facts(draw, [
        "Milk line about halfway" if green else "Full physiological maturity",
        "Black layer not visible" if green else "Dark black layer at kernel base",
        "Kernel rows visible: 14",
        "Close-up: middle third of ear",
    ])
    save(f"{kind}/split.jpg", image)

    image, draw = base(f"MAIZE {kind.upper()} - RULER", "Synthetic dimensional reference")
    draw.rounded_rectangle((115, 190, 535, 610), radius=135, fill="#e9b94c", outline="#6e4d20", width=5)
    draw.line((75, 650, 590, 650), fill="#315987", width=8)
    for index in range(20):
        x = 90 + index * 25
        draw.line((x, 650, x, 620 if index % 5 else 600), fill="#315987", width=3)
    draw.text((190, 665), "EAR LENGTH ~19 cm", fill="#315987", font=font(24))
    facts(draw, ["Scale shown in same frame", "Approximate ear length: 19 cm", "No thousand-kernel mass", "No moisture laboratory test"])
    save(f"{kind}/ruler.jpg", image)

    image, draw = base(f"MAIZE {kind.upper()} - DENSITY FRAME", "One synthetic 0.25 square metre sample")
    draw.rectangle((85, 180, 565, 650), outline="#315987", width=10)
    for x, y in ((190, 290), (380, 410)):
        draw.line((x, y + 130, x, y - 70), fill=GREEN if green else DRY, width=14)
        draw.polygon([(x, y), (x - 80, y - 35), (x - 15, y + 18)], fill=GREEN if green else DRY)
        draw.polygon([(x, y + 45), (x + 80, y + 5), (x + 20, y + 62)], fill=GREEN if green else DRY)
    draw.text((135, 600), "FRAME: 0.25 m2", fill="#315987", font=font(25))
    facts(draw, ["Density estimate: 6.8 plants/m2", "Exactly one sampling point", "No field-wide extrapolation", "Counts provided; uncertainty retained"])
    save(f"{kind}/frame.jpg", image)


def chickpea_set() -> None:
    image, draw = base("CHICKPEA - CLOSE-UP", "Synthetic upper leaf surface; not a species identification")
    draw.ellipse((80, 160, 585, 650), fill="#73a95f", outline="#37623a", width=5)
    for row in range(5):
        for col in range(7):
            x = 210 + col * 34 + (row % 2) * 12
            y = 270 + row * 36
            draw.ellipse((x, y, x + 23, y + 23), fill=CREAM, outline="#9a7a35", width=2)
    draw.ellipse((485, 475, 510, 500), fill=CREAM, outline="#9a7a35", width=2)
    facts(draw, ["Grouped clutch: about 30-40 eggs", "One separate egg nearby", "Egg diameter about 0.5 mm", "Upper surface only; underside not checked"])
    save("chickpea/img_01.jpg", image)

    image, draw = base("CHICKPEA - PLANT", "Synthetic plant-level context")
    draw.line((310, 650, 330, 190), fill=GREEN, width=14)
    for idx in range(7):
        y = 245 + idx * 55
        side = -1 if idx % 2 else 1
        draw.line((325, y, 325 + side * 145, y - 35), fill=GREEN, width=8)
        for j in range(5):
            x = 325 + side * (45 + j * 23)
            draw.ellipse((x - 20, y - 60 + j % 2 * 13, x + 20, y - 25 + j % 2 * 13), fill="#72a75e", outline="#38643c", width=2)
    draw.ellipse((410, 220, 505, 295), fill="white", outline="#d7d1bb", width=4)
    draw.ellipse((170, 500, 260, 565), fill="#70a86b", outline="#38643c", width=4)
    facts(draw, ["Chickpea morphology", "White flower and buds present", "Green filled pods present", "Flowering continues during pod fill"])
    save("chickpea/img_02.jpg", image)

    image, draw = base("CHICKPEA - CANOPY", "Synthetic top view; distribution not quantified")
    for x, y in ((175, 235), (345, 430), (475, 260), (225, 540)):
        draw.ellipse((x - 90, y - 55, x + 90, y + 55), fill="#70a85f", outline="#37623a", width=3)
    for x, y in ((245, 305), (435, 505)):
        draw.polygon([(x, y), (x - 70, y + 90), (x, y + 70), (x + 70, y + 90)], fill="#c8a66b", outline="#59482e")
        draw.ellipse((x - 12, y + 55, x + 12, y + 105), fill="#6a5435")
    draw.polygon([(120, 380), (200, 360), (180, 435), (130, 450)], fill=BG)
    facts(draw, ["Two straw-coloured moths", "Top view only; species uncertain", "Irregular edge feeding marks", "No larvae captured; no field count"])
    save("chickpea/img_03.jpg", image)

    image, draw = base("CHICKPEA - SECOND ANGLE", "Synthetic evidence limitations")
    draw.ellipse((90, 160, 590, 650), fill="#70a85f", outline="#37623a", width=5)
    draw.polygon([(280, 240), (170, 430), (285, 380), (410, 450), (330, 250)], fill="#c8a66b", outline="#59482e", width=4)
    for x, y in ((170, 525), (360, 530), (465, 350)):
        draw.ellipse((x, y, x + 90, y + 55), fill="#76a96b", outline="#38643c", width=4)
    facts(draw, ["Adult visible from above only", "Wing underside not visible", "Green pods remain intact", "Damage source cannot be linked to adult"])
    save("chickpea/img_04.jpg", image)


def main() -> None:
    smoke()
    maize_set("grain", green=False, survey="2026-09-10", target="GRAIN", cultivar="KUBANSKY 190 SV")
    maize_set("silage", green=True, survey="2026-08-20", target="SILAGE", cultivar=None)
    chickpea_set()
    generated = sorted(ROOT.rglob("*.jpg"))
    if len(generated) != 17:
        raise RuntimeError(f"expected 17 JPEG fixtures, generated {len(generated)}")
    for path in generated:
        print(f"{path.relative_to(ROOT)} {path.stat().st_size}")


if __name__ == "__main__":
    main()
