"""Build the coordinate-dependent SokuLobbies pixel art with Pillow.

The far landscape (back.png) is authored separately. The fifteen editable
room paintings in artwork/mansion_interiors are packed into background.png.
"""

import json
import math
import random
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageDraw, ImageOps


ASSETS = Path(__file__).resolve().parent / "assets"
MANSION = ASSETS / "backgrounds" / "mansion_hall_v2"
INTERIOR_ART = ASSETS.parent / "artwork" / "mansion_interiors"
FIXTURE_ART = ASSETS.parent / "artwork" / "mansion_fixtures"
MATERIAL_ART = ASSETS.parent / "artwork" / "mansion_materials"
WIDTH, HEIGHT = 3264, 2528
FLOORS = (2180, 1956, 1732, 1508, 1284, 1060)
LEFT, RIGHT = 144, 3120
CENTER = WIDTH // 2
ROOF_LEFT, ROOF_RIGHT = 234, 3016
CLOCK = (452, 748)
INNER_SHAFTS = (1188, 2120)
ROOF_OUTER_LIFTS = (352, 2908)
ROOF_CABINETS = (650, 980, 2310, 2620)
ROOF_LANTERNS = (255, 425, 695, 935, 1230, 1380)
NORMAL_LIFT, SHORTCUT_DOOR = 2, 3

INK = "#241d29"
COPPER = "#a76a4f"
BRASS = "#dcaa74"
IVORY = "#f5d7a4"


def json_file(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def layout():
    elevators = []
    platforms = []
    for row, y in enumerate(FLOORS):
        roof = row == len(FLOORS) - 1
        left, right = (ROOF_LEFT, ROOF_RIGHT) if roof else (LEFT, RIGHT)
        platforms.append(dict(left=left, top=y, width=right - left))
        for side, x in enumerate(ROOF_OUTER_LIFTS if roof else (226, 3038)):
            elevators.append(dict(
                x=x, y=y, skin=NORMAL_LIFT, left_link=None, right_link=None,
                up_link=2 * (row + 1) + side if not roof else None,
                down_link=2 * (row - 1) + side if row else None,
            ))
    first_shortcut = len(elevators)
    for y, skin in [(FLOORS[0], SHORTCUT_DOOR), (FLOORS[-1], NORMAL_LIFT)]:
        elevators.append(dict(
            x=CENTER, y=y, skin=skin, left_link=None,
            right_link=None, up_link=first_shortcut + 1 if skin == SHORTCUT_DOOR else None,
            down_link=first_shortcut if skin == NORMAL_LIFT else None,
        ))
    for x in INNER_SHAFTS:
        first_stop = len(elevators)
        for row, y in enumerate(FLOORS):
            stop = first_stop + row
            elevators.append(dict(
                x=x, y=y, skin=NORMAL_LIFT, left_link=None, right_link=None,
                up_link=stop + 1 if row + 1 < len(FLOORS) else None,
                down_link=stop - 1 if row else None,
            ))
    for y in FLOORS:
        stops = sorted(
            (index for index, lift in enumerate(elevators) if lift["y"] == y),
            key=lambda index: elevators[index]["x"],
        )
        for stop in stops:
            elevators[stop]["no_indicator"] = True
        for left_stop, right_stop in zip(stops, stops[1:]):
            elevators[left_stop]["right_link"] = right_stop
            elevators[right_stop]["left_link"] = left_stop
    # Keep the existing regular machine IDs and the observation terminal's
    # index. Append new placements so older indices are never reassigned.
    original_floors = [0] * 9 + [1] * 8 + [2] + [3] * 8 + [4] * 7
    battle_x = (426, 736, 1052, 1348, 1916, 2212, 2528, 2838)
    slots = [iter(x + (24 if row % 2 else 0) for x in battle_x)
             for row in range(len(FLOORS) - 1)]
    machines = []
    for index, row in enumerate(original_floors):
        if index == 4:
            machines.append(dict(x=CENTER + 184, y=FLOORS[row], old=True))
        else:
            machines.append(dict(x=next(slots[row]), y=FLOORS[row]))
            if index == 17:
                machines[-1]["special"] = True
    for row, xs in enumerate(slots):
        machines.extend(dict(x=x, y=FLOORS[row]) for x in xs)
    for row in (2, 4):
        machines.append(dict(x=CENTER, y=FLOORS[row], old=True))
    machines.extend(dict(x=x, y=FLOORS[-1]) for x in ROOF_CABINETS)
    # Runtime treats all observation terminals as local entry points to the
    # same match list. Regular cabinets keep their network indices.
    return dict(
        width=WIDTH, height=HEIGHT, daylight=True, layout="mansion-v2",
        layers=["assets/backgrounds/mansion_hall_v2/back.png",
                "assets/backgrounds/mansion_hall_v2/background.png", "system", "clock"],
        spawn=dict(x=CENTER, platform=0),
        clock=dict(hour="assets/backgrounds/mansion_hall_v2/hour.png",
                   minute="assets/backgrounds/mansion_hall_v2/minute.png",
                   second="assets/backgrounds/mansion_hall_v2/second.png",
                   center=dict(x=CLOCK[0], y=CLOCK[1])),
        platforms=platforms, elevators=elevators, arcades=machines,
    )


def native(values):
    return tuple(2 * value for value in values)


class ArchitectureDraw:
    """Keep the original drawing coordinates while rasterizing edges at 1× game size."""

    def __init__(self, image):
        self.draw = ImageDraw.Draw(image)

    def rectangle(self, box, fill):
        x, y, right, bottom = native(box)
        self.draw.rectangle((x, y, right + 1, bottom + 1), fill)

    def ellipse(self, box, fill):
        self.draw.ellipse(native(box), fill)

    def line(self, coords, fill, width=1):
        self.draw.line(native(coords), fill, width=max(1, 2 * width - 1))

    def polygon(self, coords, fill):
        self.draw.polygon([native(pos) for pos in coords], fill)

    def arc(self, box, start, end, fill, width=1):
        self.draw.arc(native(box), start, end, fill, width=2 * width)

    def point(self, pos, fill):
        x, y = pos
        self.rectangle((x, y, x, y), fill)


def material(name, tile_size, size, offset=(0, 0)):
    with Image.open(MATERIAL_ART / f"{name}.png") as source:
        tile = source.resize(native(tile_size), Image.Resampling.BOX).convert("RGBA")
    result = Image.new("RGBA", native(size))
    offset = native(offset)
    for y in range(-offset[1] % tile.height - tile.height, result.height, tile.height):
        for x in range(-offset[0] % tile.width - tile.width, result.width, tile.width):
            result.paste(tile, (x, y))
    return result


def facade_brick(art, box, shade=None):
    left, top, right, bottom = box
    surface = material("brick", (140, 90), (right - left + 1, bottom - top + 1), (left, top))
    if shade:
        surface = Image.blend(surface, Image.new("RGBA", surface.size, shade), 0.32)
    art.paste(surface, native((left, top)))


def slate_roof(art, x, y, span, height):
    mask = Image.new("1", native((span, height)), 0)
    draw = ArchitectureDraw(mask)
    draw.polygon([(0, height - 1), (span // 5, 3), (span * 4 // 5, 3),
                  (span - 1, height - 1)], fill=1)
    tiles = material("slate", (126, 85), (span, height), (x, y))
    # Crop a single ornamental row from the painted slate swatch.
    with Image.open(MATERIAL_ART / "slate_inlay.png") as source:
        inlay = source.crop((3, 130, source.width - 2, 309))
        inlay = inlay.resize((252, 58), Image.Resampling.BOX)
    for col in range(0, 2 * span, inlay.width):
        tiles.paste(inlay, (col, 2 * height - inlay.height))
    art.paste(tiles, native((x, y)), mask)
    d = ArchitectureDraw(art)
    d.line((x, y + height - 1, x + span // 5, y + 3,
            x + span * 4 // 5, y + 3, x + span - 1, y + height - 1),
           fill=INK, width=3)
    left, right = x + span // 5, x + span * 4 // 5
    d.line((left, y + 2, right, y + 2), fill="#613e40", width=2)
    sections = max(1, round(span / 108))
    for index in range(sections):
        start = x - 2 + (span + 4) * index // sections
        end = x - 2 + (span + 4) * (index + 1) // sections
        exterior_prop(art, "stone_cornice", (start, y + height - 4), (end - start, 16))


def exterior_prop(art, name, pos, size, mirror=False):
    with Image.open(MATERIAL_ART / f"{name}.png") as source:
        sprite = source.resize(native(size), Image.Resampling.BOX).convert("RGBA")
    if mirror:
        sprite = ImageOps.mirror(sprite)
    art.alpha_composite(sprite, native(pos))


def rooftop_landings(art):
    stations = sorted((*ROOF_OUTER_LIFTS, *INNER_SHAFTS, CENTER))
    edges = [(x // 2 - 25, x // 2 + 25) for x in stations]
    openings = zip((ROOF_LEFT // 2, *(right + 1 for _, right in edges)),
                   (*(left - 1 for left, _ in edges), ROOF_RIGHT // 2))
    for left, right in openings:
        # Fit the railing between the masonry piers rather than behind the doors.
        count = max(1, round((right - left + 1) / 120))
        for index in range(count):
            x = left + (right - left + 1) * index // count
            end = left + (right - left + 1) * (index + 1) // count
            exterior_prop(art, "railing", (x, 494), (end - x + 1, 36))
    for left, right in edges:
        facade_brick(art, (left, 465, right, 529), "#52312a")
        exterior_prop(art, "stone_pier", (left - 2, 468), (10, 62))
        exterior_prop(art, "stone_pier", (right - 7, 468), (10, 62), mirror=True)
        exterior_prop(art, "stone_cornice", (left - 3, 461), (right - left + 7, 11))


def rooftop_lanterns(art):
    draw = ArchitectureDraw(art)
    for x in ROOF_LANTERNS:
        y = 482
        draw.rectangle((x-1, y+13, x+1, 529), "#38272a")
        draw.rectangle((x-4, 527, x+4, 529), "#66433c")
        draw.polygon(((x-6,y+4),(x,y),(x+6,y+4)), "#523739")
        draw.rectangle((x-5,y+5,x+5,y+14), "#422c31")
        draw.rectangle((x-3,y+6,x+3,y+12), "#aa7956")
        draw.rectangle((x-1,y+7,x+1,y+11), "#d1a371")
        draw.line((x,y+5,x,y+13), "#87634e")
        draw.rectangle((x-6,y+14,x+6,y+15), "#61443b")


def roman_label(draw, x, y, label):
    glyphs = {
        "I": ("1", "1", "1", "1", "1"),
        "V": ("10001", "10001", "10001", "01010", "00100"),
        "X": ("10001", "01010", "00100", "01010", "10001"),
    }
    scale = 2
    width = sum(len(glyphs[ch][0]) * scale for ch in label) + len(label) - 1
    left = x - width // 2
    for ch in label:
        for row, pixels in enumerate(glyphs[ch]):
            for col, solid in enumerate(pixels):
                if solid == "1":
                    px, py = left + col * scale, y - 5 + row * scale
                    draw.rectangle((px, py, px + scale - 1, py + scale - 1), fill="#251923")
        left += len(glyphs[ch][0]) * scale + 1


def clock_face(draw, x, y):
    for radius, color in [(74, "#4d2c2b"), (71, INK), (68, COPPER), (66, BRASS),
                          (64, "#795042"), (62, "#e2c39b"), (60, "#faeac8"),
                          (39, "#f5deae")]:
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color)
    draw.arc((x - 67, y - 67, x + 67, y + 67), 189, 299, fill=IVORY, width=2)
    for tick in range(60):
        angle = (tick - 15) * math.tau / 60
        a, b = (63, 66) if tick % 5 == 0 else (64, 65)
        draw.line((x + round(math.cos(angle) * a), y + round(math.sin(angle) * a),
                   x + round(math.cos(angle) * b), y + round(math.sin(angle) * b)),
                  fill=INK if tick % 5 == 0 else COPPER, width=2 if tick % 5 == 0 else 1)
    for index, label in enumerate(("XII", "I", "II", "III", "IV", "V",
                                   "VI", "VII", "VIII", "IX", "X", "XI")):
        angle = (index - 3) * math.tau / 12
        # Wide east/west labels fit inside the rim while clearing the hands.
        dx, dy = round(math.cos(angle) * 52), round(math.sin(angle) * 52)
        roman_label(draw, x + dx, y + dy, label)
    draw.ellipse((x - 4, y - 4, x + 4, y + 4), fill=INK)
    draw.ellipse((x - 2, y - 2, x + 2, y + 2), fill=BRASS)


def exterior_window(art, x, y, width, height):
    exterior_prop(art, "window", (x, y), (width, height), mirror=x % 2 != 0)


def draw_exterior(art):
    d = ArchitectureDraw(art)
    # The low wings leave the clock and the central rooftop arch in silhouette.
    for left, top, right in ((304, 471, 688), (949, 480, 1388)):
        facade_brick(art, (left, top, right, 529))
        trim = material("sandstone", (96, 10), (right - left + 11, 8), (left, 0))
        art.paste(trim, native((left - 5, top)))
    for x, top, w, h in ((363, 481, 26, 43), (402, 481, 34, 43),
                         (508, 490, 22, 33),
                         (976, 486, 59, 39),
                         (1148, 487, 30, 37), (1193, 487, 30, 37)):
        exterior_window(art, x, top, w, h)
    for x, y, span, high in [(118, 281, 216, 116), (672, 306, 288, 174), (1302, 423, 124, 67)]:
        facade_brick(art, (x, y - 8, x + span, 529))
        pier_width = 16 if span > 200 else 12
        for index, col in enumerate((x + 2, x + span - pier_width - 2)):
            exterior_prop(art, "stone_pier", (col, y + 3),
                          (pier_width, 527 - y), mirror=index == 1)
        slate_roof(art, x - 14, y - high, span + 28, high)
    x, y = CLOCK[0] // 2, CLOCK[1] // 2
    clock_face(d, x, y)
    exterior_window(art, x - 22, y + 86, 44, 58)
    # Draw the open turret arch into the alpha channel so the real sky shows through.
    d.polygon([(738, 529), (738, 436), (752, 411), (782, 382), (816, 359),
               (850, 382), (880, 411), (894, 436), (894, 529)], fill="#6e352e")
    arch = material("sandstone", (102, 66), (139, 161), (747, 369))
    arch = Image.blend(arch, Image.new("RGBA", arch.size, "#8c4d3c"), 0.30)
    arch_mask = Image.new("1", arch.size)
    ArchitectureDraw(arch_mask).polygon(
        [(0, 160), (0, 68), (14, 45), (39, 20), (69, 0),
         (99, 20), (124, 45), (138, 68), (138, 160)], fill=1
    )
    art.paste(arch, native((747, 369)), arch_mask)
    d.polygon([(758, 529), (758, 442), (769, 422), (791, 400), (816, 381),
               (841, 400), (863, 422), (874, 442), (874, 529)], fill=(0, 0, 0, 0))
    for col in (752, 879):
        for at in (451, 466, 481, 496, 511):
            d.line((col - 3, at, col + 3, at), fill="#93513c")
    for x, y, dx, dy in ((758, 428, 5, 3), (773, 408, 5, 4), (791, 387, 4, 5),
                         (816, 372, 0, 7), (841, 387, -4, 5),
                         (859, 408, -5, 4), (874, 428, -5, 3)):
        d.line((x, y, x + dx, y + dy), fill="#8f4e37", width=2)
    for col in (696, 919):
        exterior_window(art, col, 365, 18, 60)
    exterior_window(art, 1337, 453, 54, 59)
    rooftop_landings(art)
    rooftop_lanterns(art)


# Break lines are architectural pier locations in the 2× pixel-art canvas.
# Each of the three bays uses its own painting.
INTERIORS = (
    ("entry", (565, 1067), "#6b382d", "#a46b4d"),
    ("tea", (566, 1091), "#674139", "#ac7758"),
    ("gallery", (501, 1026), "#5e3442", "#946456"),
    ("library", (597, 1051), "#644034", "#a9694f"),
    ("roofhall", (598, 1034), "#764336", "#b77b5a"),
)


# From the ground floor to the rooftop, each walkway has its own finish.
FLOOR_SURFACES = ("terracotta", "chevron", "runner", "parquet", "planks", "sandstone")


def floor_edge(art, left, y, right, row):
    name = FLOOR_SURFACES[row]
    width = right - left + 1
    # Draw the tread directly beneath the feet; the room art starts at y + 19.
    tread = material(name, (72 if row in (0, 2, 5) else 96, 15), (width, 15))
    fade = Image.new("L", tread.size)
    draw = ImageDraw.Draw(fade)
    for height in range(tread.height):
        draw.line((0, height, tread.width - 1, height), fill=32 + 7 * height // 2)
    shaded = Image.composite(Image.new("RGBA", tread.size, "#472c27"), tread, fade)
    art.paste(shaded, native((left, y)))
    edge = ArchitectureDraw(art)
    for height, color in enumerate(("#694734", "#58382f", "#4b302c", "#49302d", "#523531"), 15):
        edge.rectangle((left, y + height, right, y + height), fill=color)


FLOOR_DIGITS = (
    ("0110", "1110", "0110", "0110", "0110", "1111"),
    ("0110", "1001", "0010", "0100", "1000", "1111"),
    ("1110", "0001", "0110", "0001", "1001", "0110"),
    ("0010", "0110", "1010", "1111", "0010", "0010"),
    ("1111", "1000", "1110", "0001", "1001", "0110"),
)


def fixture(name):
    with Image.open(FIXTURE_ART / f"{name}.png") as source:
        return source.convert("RGBA")


def pixel_sprite(image, size):
    """Keep fine painted details at the native sprite size."""
    return image.resize(size, Image.Resampling.BOX)


def interior(art):
    draw = ArchitectureDraw(art)
    plaque = fixture("plaque").resize(native((20, 14)), Image.Resampling.BOX)
    left, right = LEFT // 2, RIGHT // 2
    for row, (theme, piers, stone, highlight) in enumerate(INTERIORS):
        ceiling = FLOORS[row + 1] // 2
        floor = FLOORS[row] // 2
        facade_brick(art, (left, ceiling, right, floor), stone)

        boundaries = (left + 58, *piers, right - 58)
        for index, (start, end) in enumerate(zip(boundaries, boundaries[1:]), 1):
            x, y = start + 5, ceiling + 19
            w, h = end - start - 10, floor - y - 2
            with Image.open(INTERIOR_ART / f"{theme}-{index}.png") as source:
                panel = ImageOps.fit(
                    source.convert("RGB"), native((w, h)), Image.Resampling.BOX, centering=(0.5, 0.35)
                )
                art.paste(panel, native((x, y)))
            draw.line((x, y, x, floor - 2), fill="#33232a", width=2)
            draw.line((x + w - 1, y, x + w - 1, floor - 2), fill="#33232a", width=2)
            draw.line((x + 2, floor - 3, x + w - 2, floor - 3), fill=highlight)

        # Let the carved piers cover the seams between paintings.
        pier = "stone_pier" if theme in ("entry", "roofhall") else "wood_pier"
        for index, x in enumerate(boundaries):
            exterior_prop(art, pier, (x - 8, ceiling + 18),
                          (17, floor - ceiling - 18), mirror=index % 2 != 0)

        # Set the side doors into the wall panelling instead of adding a second arch.
        for shaft in INNER_SHAFTS:
            x = shaft // 2
            draw.rectangle((x - 21, floor - 57, x + 21, floor - 1), fill="#382321")
            exterior_prop(art, pier, (x - 24, floor - 58), (7, 58))
            exterior_prop(art, pier, (x + 17, floor - 58), (7, 58), mirror=True)
            lintel = "stone_cornice" if pier == "stone_pier" else "wood_cornice"
            exterior_prop(art, lintel, (x - 25, floor - 63), (50, 7))
        for x in (92, *(shaft // 2 + 29 for shaft in INNER_SHAFTS), 1518):
            y = floor - 69
            art.alpha_composite(plaque, native((x, y)))
            # Center the 4×6 ink bounds in the 20×14 plaque on the pixel grid.
            for dy, pixels in enumerate(FLOOR_DIGITS[row], 4):
                for dx, pixel in enumerate(pixels, 8):
                    if pixel == "1":
                        draw.point((x + dx, y + dy), fill="#e0b987")
        floor_edge(art, left, ceiling, right, row + 1)
    floor_edge(art, left - 9, FLOORS[0] // 2, right + 9, 0)


def grounds(art, rng):
    d = ArchitectureDraw(art)
    top = FLOORS[0] // 2 + 20
    w, h = WIDTH // 2, HEIGHT // 2
    center = w // 2
    d.rectangle((0, top, w, h), fill="#3e6f56")
    paving = material("sandstone", (126, 77), (w, h - top))
    art.paste(paving.crop(native((0, 0, w, 25))), native((0, top)))
    path = Image.new("1", paving.size)
    ArchitectureDraw(path).polygon([(center - 142, 0), (center + 142, 0),
                                  (center + 344, h - top), (center - 344, h - top)], fill=1)
    art.paste(paving, native((0, top)), path)
    for i in range(650):
        y = rng.randint(top + 29, h - 1)
        x = rng.randrange(w)
        if abs(x - center) > 154 + (y - top) * 202 / (h - top):
            d.line((x, y, x + rng.randint(1, 5), y), fill=rng.choice(["#538164", "#34614b", "#63906b"]))
    beds = ((38, 58, 82, 30), (109, 105, 112, 42), (236, 72, 127, 47),
            (364, 139, 116, 43), (490, 91, 83, 33),
            (1094, 89, 102, 38), (1152, 147, 118, 43),
            (1274, 62, 108, 41), (1360, 126, 135, 50), (1506, 85, 101, 38))
    for index, (x, offset, span, height) in enumerate(beds):
        y = top + offset - height
        d.ellipse((x - 6, y + height - 9, x + span + 5, y + height + 7), fill="#305448")
        exterior_prop(art, "ivy" if index in (0, 4, 5, 9) else "roses",
                      (x, y), (span, height), mirror=index % 2 != 0)


def simple_background():
    art = Image.new("RGBA", (WIDTH, HEIGHT))
    draw_exterior(art)
    d = ArchitectureDraw(art)
    left, right = LEFT // 2, RIGHT // 2
    for world_y in FLOORS[:-1]:
        floor = world_y // 2
        with Image.open(ASSETS.parent / "artwork" / "mansion_simple_red.png") as source:
            tile = source.convert("RGBA").resize((512, 256), Image.Resampling.BOX)
        tile = Image.blend(Image.new("RGBA", tile.size, "#74383d"), tile, 0.48)
        band = Image.new("RGBA", native((right-left+1, 112)), "#74383d")
        for x in range(0, band.width, tile.width):
            band.paste(tile, (x, 0))
        art.paste(band, native((left, floor-111)))
        d.rectangle((left, floor-3, right, floor+3), "#58303a")
        d.line((left, floor-3, right, floor-3), "#9a5957", width=2)
    top = FLOORS[0] // 2 + 4
    d.rectangle((0, top, WIDTH//2-1, HEIGHT//2-1), "#41605a")
    d.polygon([(660,top),(972,top),(1160,HEIGHT//2-1),(472,HEIGHT//2-1)], "#a48172")
    art.save(MANSION / "simple.png", optimize=True)


def architecture():
    rng = random.Random(206)
    art = Image.new("RGBA", (WIDTH, HEIGHT))
    draw_exterior(art)
    interior(art)
    grounds(art, rng)
    art.save(MANSION / "background.png", optimize=True)
    for name, size, weight, color in [
        ("hour", 126, 5, INK), ("minute", 162, 4, "#533442"), ("second", 158, 2, "#a23e40"),
    ]:
        hand = Image.new("RGBA", (size, size))
        d = ArchitectureDraw(hand)
        c = size // 4
        d.polygon([(c, 1), (c + weight, 12), (c + weight // 2, c + 7),
                   (c, c + 11), (c - weight // 2, c + 7), (c - weight, 12)], fill=color)
        d.ellipse((c - 2, c - 2, c + 2, c + 2), fill=BRASS)
        hand.save(MANSION / f"{name}.png")


def screen(kind, frame=0):
    watch = kind == "hostlist"
    image = Image.new("RGBA", (32, 24), "#2d2025" if watch else "#301d24")
    d = ImageDraw.Draw(image)
    d.rectangle((1, 1, 30, 22), outline="#88644a" if watch else "#78404a")
    for y in range(3, 21, 3):
        d.line((2, y, 29, y), fill="#39292c" if watch else "#442631")
    accent = "#efcc8c" if watch else "#e8a28f"
    if watch:
        d.polygon([(5, 11), (9, 7), (15, 5), (22, 7), (26, 11),
                   (22, 15), (15, 17), (9, 15)], outline=accent)
        d.ellipse((12, 8, 18, 14), fill=accent)
        d.rectangle((14, 10, 16, 12), fill=INK)
    elif kind == "loading":
        for x in (7, 14, 21):
            d.rectangle((x, 9, x + 3, 13), accent)
    elif kind == "select":
        for x in (7, 18):
            d.rectangle((x, 6, x + 6, 14), outline=accent)
            d.line((x + 1, 16, x + 5, 16), fill=accent)
    else:
        d.line((6, 7, 12, 12, 6, 17), fill=accent, width=2)
        d.line((25, 7, 19, 12, 25, 17), fill=accent, width=2)
        d.point((15, 10 + frame % 6), fill=IVORY)
    d.line((5, 20, 13 + (frame % 8), 20), fill=accent)
    return image


def cabinet_sprite(source, screen_box):
    sprite = Image.new("RGBA", (56, 88))
    # Fit the painted bezel to the exact aperture used by the game.
    left, top, right, bottom = screen_box
    source_cols, target_cols = (0, left, right, source.width), (0, 12, 44, 56)
    source_rows, target_rows = (0, top, bottom, source.height), (0, 16, 40, 88)
    for row in range(3):
        for col in range(3):
            if row == 1 and col == 1:
                continue
            tile = source.crop((source_cols[col], source_rows[row],
                                source_cols[col + 1], source_rows[row + 1]))
            size = (target_cols[col + 1] - target_cols[col],
                    target_rows[row + 1] - target_rows[row])
            sprite.paste(pixel_sprite(tile, size), (target_cols[col], target_rows[row]))
    return sprite


def fixture_tone(image, lift, warmth):
    # Grade the existing painted materials, keeping their detail and alpha.
    red, green, blue, alpha = image.split()
    def curve(channel, gain, bias):
        return channel.point([min(255, round(value * gain + bias)) for value in range(256)])
    return Image.merge("RGBA", (
        curve(red, 1.04 + warmth, lift),
        curve(green, 1.10, lift + 4),
        curve(blue, 1.16 - warmth, lift + 8),
        alpha,
    ))


def cabinet_outline(sprite, color):
    # Flood fill only the outside; keep enclosed screen apertures untouched.
    padded = Image.new("RGBA", (sprite.width + 6, sprite.height + 6))
    padded.paste(sprite, (3, 3))
    sprite = padded
    alpha = sprite.getchannel("A")
    outside = Image.new("L", (sprite.width + 2, sprite.height + 2))
    outside.paste(alpha.point(lambda value: 255 if value else 0), (1, 1))
    ImageDraw.floodfill(outside, (0, 0), 128)
    outside = outside.crop((1, 1, sprite.width + 1, sprite.height + 1))
    outside = outside.point(lambda value: 255 if value == 128 else 0)
    rim = ImageChops.multiply(alpha.filter(ImageFilter.MaxFilter(7)), outside)
    result = Image.new("RGBA", sprite.size, color)
    result.putalpha(rim)
    result.alpha_composite(sprite)
    return result


def arcades():
    path = ASSETS / "arcades" / "v2"
    viewer = cabinet_sprite(fixture("viewer"), (37, 121, 191, 230))
    battle = cabinet_sprite(fixture("battle"), (174, 266, 637, 618))
    for name, sprite, count in (("arcade_old", fixture_tone(viewer, 16, -0.10), 14),
                                ("arcade1", fixture_tone(battle, 18, 0.10), 8)):
        outlined = cabinet_outline(sprite, "#8ccbc0")
        for suffix, frame, offset in (("", outlined, 0), ("_plain", sprite, 3)):
            atlas = Image.new("RGBA", (count * outlined.width, outlined.height))
            for i in range(count):
                atlas.paste(frame, (i * outlined.width + offset, offset))
            atlas.save(path / f"{name}{suffix}.png")
    manifest = path / "list.json"
    config = json.loads(manifest.read_text(encoding="utf-8"))
    for cabinet in config["arcades"]:
        cabinet.update(offsetX=15, offsetY=19)
    json_file(manifest, config)
    # Keep the original animation sheet packing and cadence.
    intro = Image.new("RGB", (576, 600))
    for i in range(437):
        intro.paste(screen("intro", i // 5), (i % 18 * 32, i // 18 * 24))
    intro.save(path / "intro.png")
    for name in ("hostlist", "select", "loading"):
        screen(name).save(path / f"{name}.png")


def lift_cage(leaf, size, opening_top):
    w, h = size
    cage = Image.new("RGBA", size, "#33231f")
    draw = ImageDraw.Draw(cage)
    draw.rectangle((6, opening_top, w - 7, h - 1), fill="#251918")
    for col in range(12, w - 10, 10):
        draw.line((col, opening_top + 1, col, h - 7), fill="#352420")
    draw.rectangle((6, h - 6, w - 7, h - 1), fill="#4d342a")
    # Use the edge of the painted leaf as real wood grain for the jamb.
    grain = leaf.crop((1, 2, max(4, leaf.width // 14), leaf.height - 2))
    jamb = pixel_sprite(grain, (6, h))
    cage.alpha_composite(jamb, (0, 0))
    cage.alpha_composite(ImageOps.mirror(jamb), (w - 6, 0))
    trim = leaf.crop((0, 0, leaf.width, max(4, leaf.height // 17)))
    cage.alpha_composite(pixel_sprite(trim, (w, 6)), (0, 0))
    return cage


def elevator_atlases():
    path = ASSETS / "elevators" / "v2"
    narrow = fixture("lift_leaf")
    doors = pixel_sprite(narrow, (31, 106))
    elevator = Image.new("RGBA", (136, 144))
    elevator.paste(ImageOps.mirror(doors), (0, 38))
    elevator.paste(doors, (31, 38))
    elevator.paste(lift_cage(narrow, (74, 112), 6), (62, 32))
    fixture_tone(elevator, 20, -0.13).save(path / "elevator.png")

    wide = fixture("entrance_leaves")
    entrance = Image.new("RGBA", (400, 188))
    seam = wide.width // 2
    entrance.paste(pixel_sprite(wide.crop((0, 0, seam, wide.height)), (96, 144)), (0, 44))
    entrance.paste(pixel_sprite(wide.crop((seam, 0, wide.width, wide.height)), (94, 144)), (96, 44))
    frame = lift_cage(narrow, (210, 188), 44)
    transom = wide.crop((22, 11, wide.width - 22, 128))
    frame.alpha_composite(pixel_sprite(transom, (190, 32)), (10, 8))
    entrance.paste(frame, (190, 0))
    fixture_tone(entrance, 20, -0.13).save(path / "big_door.png")


if __name__ == "__main__":
    manifest = MANSION.parent / "list.json"
    classic = json.loads(manifest.read_text(encoding="utf-8"))[0]
    json_file(manifest, [classic, layout()])
    architecture()
    simple_background()
    arcades()
    elevator_atlases()
