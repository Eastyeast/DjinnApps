"""Procedural scenery and soft-surface renderer."""

from PIL import Image, ImageDraw, ImageFilter, ImageChops, ImageColor, ImageTk
from cmath import exp
from math import ceil, floor
from functools import lru_cache
import random
from .world import SKIES, FLOORS, COLORS, point, segments, contains, clamp

PAINT = dict(
    board="#ce8952",
    ramp="#43dbce",
    bucket="#51adff",
    goal="#ffcb55",
    funnel="#bacadc",
    heater="#ff683e",
    freezer="#8ee9ff",
    bounce="#f964af",
    sticky="#ffd326",
    windmill="#eaa361",
    conveyor="#696784",
    slider="#6ab3ee",
    swinger="#74abde",
    peg="#85eaff",
    blade="#cccccc",
    fan="#72e4fc",
    magnet="#ff5474",
    portal="#cc85ff",
    sponge="#ffce46",
    pegs="#85eaff",
)


def mix(a, b, f):
    return tuple(round(x + (y - x) * f) for x, y in zip(a, b))


def scene(w, h, floor, bg, fl):
    rng = random.Random(713)
    im = Image.new("RGB", (w, h))
    pen = ImageDraw.Draw(im, "RGBA")
    floor = max(0, min(h, floor))
    for top, end, palette in [(0, floor, SKIES[bg]), (floor, h, FLOORS[fl])]:
        a, b = map(ImageColor.getrgb, palette[1:])
        for y in range(top, end):
            pen.line((0, y, w, y), mix(a, b, (y - top) / (end - top)))
    if bg != 15 and floor:
        for i in range(105):
            x, y = rng.randrange(w), rng.randrange(floor)
            r = rng.uniform(4, 35)
            alpha = rng.randrange(6, 23)
            if bg in (2, 5, 11):
                r, alpha = rng.uniform(0.4, 1.8), rng.randrange(70, 245)
            if bg in (6, 13):
                r *= 1.7
            pen.ellipse((x - r, y - r, x + r, y + r), (255, 225, 255, alpha))
        if bg not in (2, 5, 11):
            im = im.filter(ImageFilter.GaussianBlur(4))
            pen = ImageDraw.Draw(im, "RGBA")
        if bg == 9:
            pen.ellipse(
                (w * 0.5 - 73, floor * 0.48 - 73, w * 0.5 + 73, floor * 0.48 + 73),
                "#ffbe73",
            )
        if bg in (1, 9, 12, 14):
            for layer in range(3):
                pts = [
                    (x, floor * (0.56 + 0.14 * layer + rng.random() * 0.14))
                    for x in range(-80, w + 85, 80)
                ]
                pen.polygon([(0, floor), *pts, (w, floor)], (23, 7, 35, 86))
    if floor < h:
        for i in range(w // 2):
            y = rng.randrange(floor, h)
            x = rng.randrange(-100, w)
            length = rng.randrange(18, 170) if fl in (0, 6, 11, 13) else 4
            pen.line(
                (x, y, x + length, y), rng.choice([(255, 250, 209, 20), (0, 0, 12, 26)])
            )
        if fl in (0, 9, 14):
            dh = 36 if fl == 0 else 18
            for j, y in enumerate(range(floor, h, dh)):
                pen.line((0, y, w, y), (14, 6, 22, 115), 2)
                pen.line((0, y + 2, w, y + 2), (255, 235, 211, 48))
                dw = 364 if fl == 0 else 62
                for x in range((j % 2) * dw // 2, w, dw):
                    pen.line((x, y, x, y + dh), (14, 6, 22, 110), 2)
        pen.line((0, floor, w, floor), (255, 232, 206, 144), 2)
    return im


@lru_cache(maxsize=32)
def shading(rgb,finish):
    gloss = {"Glossy": 1, "Clear": 1.25, "Matte": 0.12}[finish]
    alpha = {"Glossy": 224, "Clear": 96, "Matte": 255}[finish]
    channels = []
    for j, c in enumerate(rgb):
        table = []
        for n in range(256):
            light = (n - 128) / 52
            tint = c * (0.94 + 0.32 * min(light, 0)) + max(0, light) * 24
            shine = min(1, max(0, (light - 0.86) * 2.35) ** 2) * gloss * 0.85
            table.append(int(clamp(tint + (255 - tint) * shine, 0, 255)))
        channels.append(table)
    edge = [round(max(0, 1 - abs(n - 111) / 45) * 68 * gloss) for n in range(256)]
    op = [round( clamp((n - 76) / 52, 0, 1) * (alpha + max(0, 190 - n) * 0.35)) for n in range(256)]
    return channels, edge, op, gloss


def gel(canvas, pool, screen, s, sl, w, h, blend=1):
    pts = []
    for d in pool.drops:
        # Never interpolate across a portal jump.
        shift = (d.previous - d.p) * (1 - blend) if blend < 1 and (pool.spout is not None or d in pool.pulled) and abs(d.previous - d.p) < 3 else 0j
        x, y = screen(d.p + shift)
        if -30 < x < w + 30 and -30 < y < h + 30:
            pts.append((x, y, d, shift))
    if not pts:
        return None
    # Keep the sampling grid fixed to the screen as the blob changes size.
    stride = ceil(2 * max(1.5, s / 4, (w * h / 400000) ** .5))
    step = stride / 2
    r = max(1.5, s / step * 1.36)
    pad = round(5 * r * step)
    x0 = floor((min(pt[0] for pt in pts) - pad) / stride) * stride
    y0 = floor((min(pt[1] for pt in pts) - pad) / stride) * stride
    width = 2 * ceil((max(pt[0] for pt in pts) - x0 + pad) / stride)
    height = 2 * ceil((max(pt[1] for pt in pts) - y0 + pad) / stride)
    mask = Image.new("L", (width, height))
    draw = ImageDraw.Draw(mask)
    for x, y, _, _ in pts:
        a, b = (x - x0) / step, (y - y0) / step
        draw.ellipse((a - r, b - r, a + r, b + r), 255)
    # A stationary lip joins the interpolated falling rows at the pointer.
    # It lives only in the mask, so release leaves no suspended particles.
    if pool.spout is not None:
        x, y = screen(pool.spout)
        a, b = (x - x0) / step, (y - y0) / step
        draw.ellipse((a-1.48*r, b-1.12*r, a+1.48*r, b+1.5*r), 255)
    surface = mask.filter(ImageFilter.GaussianBlur(r * 0.65))
    soft = surface.filter(ImageFilter.GaussianBlur(r * 1.7))
    diff = ImageChops.subtract(
        ImageChops.offset(soft, -2, -3), ImageChops.offset(soft, 2, 3), 1.1, 128
    )
    tables, rim, opacity, gloss = shading(tuple(sl["col"]), sl["type"])
    channels = [diff.point(table) for table in tables]
    edge = surface.point(rim)
    op = surface.point(opacity)
    im = Image.merge(
        "RGBA", [*[ImageChops.add(c, edge) for c in channels], ImageChops.add(op, edge)]
    )
    # Skip transparent space when scaling and uploading tall, wide scenes.
    # Use even sample coordinates so half-pixel strides join exactly.
    bands = []
    if width * height * step**2 > 65000:
        alpha = im.getchannel("A")
        band = max(32, 2 * round(64 / step))
        for top in range(0, height, band):
            bottom = min(height, top + band)
            bounds = alpha.crop((0, max(0, top-2), width, min(height, bottom+2))).getbbox()
            if bounds:
                left = max(0, bounds[0] // 2 * 2 - 6)
                right = min(width, (bounds[2]+1) // 2 * 2 + 6)
                bands.append((left, top, right, bottom))
    if not bands or sum((b-a)*(v-u) for a,u,b,v in bands) > width*height*.72:
        bands = [(0, 0, width, height)]
    accents = [pt for pt in pts if (sl["beads"] and pt[2].seed % 6 == 0)
               or (sl["glit"] and pt[2].seed % 7 == 0)
               or (gloss > .5 and pt[2].seed % 43 == 1)]
    photos = []
    for left, top, right, bottom in bands:
        # Include neighboring rows in the bilinear filter at each join.
        start, end = max(0, top-2), min(height, bottom+2)
        tile = im if (left,start,right,end) == (0,0,width,height) else im.crop((left,start,right,end))
        tile = tile.resize((round((right-left)*step), round((end-start)*step)),
                           Image.Resampling.BILINEAR)
        ox, oy = x0 + round(left*step), y0 + round(start*step)
        decorate(tile, accents, screen, s, sl, gloss, ox, oy)
        if start != top or end != bottom:
            tile = tile.crop((0, round((top-start)*step), tile.width, round((bottom-start)*step)))
        photo = ImageTk.PhotoImage(tile, master=canvas)
        canvas.create_image(ox, y0+round(top*step), image=photo, anchor="nw", tags="gel")
        photos.append(photo)
    return photos


def decorate(im, pts, screen, s, sl, gloss, x0, y0):
    draw = ImageDraw.Draw(im)
    for x, y, d, shift in pts:
        if not y0-2*s <= y <= y0+im.height+2*s:
            continue
        i = d.seed
        a, b = x - x0, y - y0
        if sl["beads"] and i % 6 == 0:
            bx, by = screen(d.bead + shift)
            a, b = round(bx) - x0, round(by) - y0
            q = max(1, round(s * .60))
            draw.ellipse((a - q, b - q, a + q, b + q), COLORS[(i // 6) % 6], "#ffefff")
            draw.ellipse((a - q * 0.55, b - q * 0.6, a, b), "white")
        elif sl["glit"] and i % 7 == 0:
            q = max(2, s * 0.66)
            draw.line((a - q, b, a + q, b), "#fff4c1")
            draw.line((a, b - q, a, b + q), "white")
        elif i % 43 == 1 and gloss > 0.5:
            q = max(1.4, s * 0.62)
            draw.arc((a - q, b - q, a + q, b + q), 180, 295, "#fff3fa", 2)



def draw_piece(c, o, t, screen, s, drops, layer):
    k = o["k"]
    color = PAINT[o.get("st", k)]
    ink = "#251b37"
    kw = dict(tags=layer)

    def line(a, b, col, width):
        c.create_line(
            *screen(a),
            *screen(b),
            fill=col,
            width=max(1, width * s),
            capstyle="round",
            **kw,
        )

    def dot(p, r, col, outline=ink):
        x, y = screen(p)
        c.create_oval(
            x - r * s,
            y - r * s,
            x + r * s,
            y + r * s,
            fill=col,
            outline=outline,
            width=2,
            **kw,
        )

    for a, b in segments(o, t):
        if k == "peg":
            dot(a, 1.25, COLORS[int(o.get("hue", 0) // 40) % 6])
            dot(a - 0.23 + 0.34j, 0.24, "white", "white")
            continue
        axis = (b - a) / (abs(b - a) or 1)
        line(a, b, ink, 2.8)
        line(a, b, color, 2.1)
        line(a + 0.54j, b + 0.54j, "#fff1da", 0.21)
        if k in ("swinger", "windmill"):
            dot(a if k == "swinger" else point(o), 1.5, "#fff1bd")
        if k == "conveyor":
            for i in range(min(160, int(abs(b - a) / 4))):
                p = a + axis * (4 * i + (t * 10 * o.get("dir", 1)) % 4)
                v = axis * o.get("dir", 1)
                for j in (-1, 1):
                    line(p - v * (0.65 + 0.55j * j), p, "white", 0.25)
        if k == "board":
            for p in (a, b):
                dot(p, 0.36, "#ffdeb1", "#5c392c")
    if k == "goal":
        p = point(o) + o["w"] / 2
        n = sum(contains(o, d.p) for d in drops)
        x, y = screen(p + 3j)
        c.create_rectangle(
            x - 33, y - 11, x + 33, y + 11, fill=ink, outline=color, **kw
        )
        c.create_text(
            x,
            y,
            text=f"{min(100,round(n*155/(o['w']*o['h'])))}%",
            fill=color,
            font=("TkDefaultFont", 10, "bold"),
            **kw,
        )
    elif k in ("magnet", "sponge", "fan", "portal"):
        p, r = point(o), o["R"]
        if k == "portal":
            color = "#65ecff" if o.get("c") else "#c681ff"
            dot(p, r, ink, color)
            for i in range(18):
                dot(
                    p + r * (0.2 + 0.035 * i) * exp(1j * (t * 3 + i * 0.54)),
                    r * 0.06,
                    color,
                    color,
                )
        elif k == "fan":
            v = complex(o["dx"], -o["dy"])
            dot(p, r, ink, color)
            for i in range(4):
                line(p, p + exp(1j * (t * 8 + i * 1.571)) * r * 0.72, color, r * 0.39)
            c.create_line(
                *screen(p + v * r * 1.3),
                *screen(p + v * r * 5),
                arrow="last",
                width=2,
                fill=color,
                **kw,
            )
        elif k == "magnet":
            dot(p, r, ink, color)
            line(p - r * 0.45, p + r * 0.45, color, r * 0.2)
            if o.get("dir", 1) > 0:
                line(p - 0.45j * r, p + 0.45j * r, color, r * 0.2)
        else:
            x, y = screen(p)
            q = r * s * 0.83
            c.create_rectangle(
                x - q, y - q, x + q, y + q, outline=ink, fill=color, width=2, **kw
            )
            for i in range(7):
                dot(
                    p + r * (i % 3 * 0.49 - 0.48 + 1j * (i // 3 * 0.48 - 0.49)),
                    r * 0.095,
                    "#c98225",
                    "#c98225",
                )
