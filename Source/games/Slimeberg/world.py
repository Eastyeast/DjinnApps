"""Build coordinates use particle radii, positive Y points up."""

import math
import random
from cmath import exp
from collections import defaultdict
from copy import deepcopy

COLORS = ("#ff7ac8", "#5ff0b0", "#b6ff4a", "#5ab8ff", "#b57cff", "#ffa24a")
FINISH = ("Clear", "Glossy", "Matte")
DEFAULT = dict(
    slimeBuild=1,
    items=[],
    look=dict(bg=0, fl=0),
    slime=dict(col=[255, 122, 200], glit=False, beads=False, th=0.5, type="Glossy"),
)

SKIES = {
    0: ("Purple bokeh", "#261f38", "#3b2f55"),
    1: ("Sunset", "#381a61", "#fa8052"),
    2: ("Night stars", "#030514", "#1a1f4d"),
    3: ("Ocean", "#052e57", "#0f8ca8"),
    4: ("Candy", "#ffc7e6", "#c2f2e6"),
    5: ("Space", "#030008", "#2a0f40"),
    6: ("Sunny sky", "#4d99f2", "#c2e6ff"),
    7: ("Studio", "#dcdce8", "#9e9eb3"),
    8: ("Aurora", "#020816", "#18d68a"),
    9: ("Synthwave", "#150038", "#ff5299"),
    10: ("Lava cave", "#0d0505", "#a8320f"),
    11: ("Snowfall", "#7389b3", "#cfdef2"),
    12: ("Desert", "#f28c4d", "#ffdb8f"),
    13: ("Cotton clouds", "#bda3f2", "#ffcce6"),
    14: ("Forest", "#1f4d33", "#609e60"),
    15: ("Plain white", "#f5f5fa", "#f5f5fa"),
}
FLOORS = {
    0: ("Wood", "#42291a", "#754d2e"),
    1: ("Marble", "#eee", "#9fa0b3"),
    2: ("Grass", "#1a5217", "#47941f"),
    3: ("Concrete", "#6b6b6b", "#808080"),
    5: ("Sand", "#c7a96e", "#ebcc91"),
    6: ("Ice", "#8cd1f2", "#dbf5ff"),
    7: ("Pink carpet", "#b83d75", "#9e3563"),
    8: ("Snow", "#d6e6f7", "#fff"),
    9: ("Brick", "#9e3f2e", "#8c8c85"),
    10: ("Lava", "#1f0805", "#ff6a0d"),
    11: ("Gold", "#9e751f", "#ffd152"),
    13: ("Water", "#0d4d80", "#33a1bf"),
    14: ("Cobblestone", "#85807a", "#383838"),
}

PIECES = dict(
    board="Board",
    ramp="Ramp",
    funnel="Funnel",
    bucket="Bucket",
    pegs="Pegs",
    bounce="Bouncy board",
    sticky="Sticky board",
    conveyor="Conveyor",
    slider="Sliding board",
    swinger="Swinging arm",
    fan="Fan",
    magnet="Magnet",
    portal="Portals",
    heater="Heater pad",
    freezer="Freezer pad",
    windmill="Windmill",
    sponge="Sponge",
    goal="Goal cup",
)
LINES = {
    "board",
    "bounce",
    "sticky",
    "conveyor",
    "slider",
    "swinger",
    "heater",
    "freezer",
}
RADII = dict(magnet=7.8, portal=6.4, fan=2.6, sponge=6, windmill=13)
LIMIT = 1000


def point(o, suffix=""):
    return complex(o["x" + suffix], o["y" + suffix])


def clamp(x, a, b):
    return max(a, min(x, b))


def validate(doc):
    if (
        not isinstance(doc, dict)
        or type(doc.get("slimeBuild")) is not int
        or doc["slimeBuild"] != 1
        or not isinstance(doc["items"], list)
        or len(doc["items"]) > 400
    ):
        raise ValueError
    data = deepcopy(DEFAULT)
    for i, o in enumerate(doc["items"]):
        k = o["k"]
        if k not in LINES | {"peg", "goal", "blade"} | RADII.keys():
            raise ValueError
        row = {"k": k}
        for key in "g x y x1 y1 x2 y2 dir ph dx dy hue R w h pid c up".split():
            if key in o:
                v = o[key]
                if type(v) not in (int, float) or not abs(v) <= 100000:
                    raise ValueError
                row[key] = v
        if o.get("st") in ("bucket", "goal", "funnel", "ramp"):
            row["st"] = o["st"]
        row.setdefault("g", -i - 1)
        if k in RADII or k == "goal":
            if any(field in row for field in ("x1", "x2", "y1", "y2")):
                raise ValueError
            point(row)
            if k in RADII:
                row.setdefault("R", RADII[k])
                if not 0.1 <= row["R"] <= 250:
                    raise ValueError
            if k == "goal" and not (0.01 <= row["w"] <= 2000 and 0.01 <= row["h"] <= 2000):
                raise ValueError
            if k == "fan" and not 0.01 <= abs(complex(row["dx"], row["dy"])) <= 1.01:
                raise ValueError
            if k == "portal":
                row.setdefault("pid", row["g"])
        else:
            point(row, "1")
            point(row, "2")
        data["items"].append(row)
    for key, options in (("bg", SKIES), ("fl", FLOORS)):
        v = doc.get("look", {}).get(key, 0)
        if type(v) != int or v not in options:
            raise ValueError
        data["look"][key] = v
    sl = data["slime"]
    for key in sl:
        sl[key] = doc.get("slime", {}).get(key, sl[key])
    if (
        sl["type"] not in FINISH
        or type(sl["th"]) not in (float, int)
        or not 0 <= sl["th"] <= 1
        or not isinstance(sl["col"], list)
        or len(sl["col"]) != 3
        or not all(type(x) in (int, float) and 0 <= x <= 255 for x in sl["col"])
        or not all(type(sl[x]) == bool for x in ("glit", "beads"))
    ):
        raise ValueError
    sl["col"] = list(map(round, sl["col"]))
    return data


def piece(items, k, a, b, flip=False):
    g = 1 + max([0] + [o["g"] for o in items] + [o.get("pid", 0) for o in items])
    s = -1 if flip else 1
    rows = []

    def line(p, q, kind="board", **extra):
        rows.append(
            dict(g=g, k=kind, x1=p.real, y1=p.imag, x2=q.real, y2=q.imag, **extra)
        )

    if k in LINES:
        if abs(a - b) > 2:
            line(a, b, k, dir=s, ph=0)
    elif k == "ramp":
        d = 14 * s - 6j
        line(a - d, a + d, st=k)
    elif k == "funnel":
        for side in (-1, 1):
            p = a + side * 5.5 - 3j
            line(a + side * 16 + 9j, p, st=k)
            line(p, p - 8j, st=k)
    elif k in ("bucket", "goal"):
        w, h = (10, 7) if k == "bucket" else (12, 10)
        line(a - w - h * 1j, a + w - h * 1j, st=k)
        for side in (-1, 1):
            line(a + side * w - h * 1j, a + side * (w + 4) + h * 1j, st=k)
        if k == "goal":
            rows.append(
                dict(g=g, k=k, x=a.real - w, y=a.imag + h - 1, w=w * 2, h=h * 2 - 1)
            )
    elif k == "pegs":
        for i in range(4):
            n = 4 - i % 2
            for j in range(n):
                p = a + 10 * (j - (n - 1) / 2) + (1.5 - i) * 9j
                line(p, p, "peg", hue=(200 + i * 55 + j * 40) % 360)
    else:
        o = dict(k=k, g=g, x=a.real, y=a.imag, R=RADII[k], dir=s)
        if k == "fan":
            v = (b - a) / abs(b - a) if abs(b - a) > 2 else 1 + 0j
            o.update(dx=v.real, dy=-v.imag)
        if k == "portal":
            pairs = defaultdict(list)
            for other in items:
                if other["k"] == k:
                    pairs[other["pid"]].append(other)
            lone = next((p[0] for p in pairs.values() if len(p) == 1), None)
            o.update(
                pid=lone["pid"] if lone else g, c=1 - lone.get("c", 0) if lone else 0
            )
        rows.append(o)
    return rows


def segments(o, t):
    k = o["k"]
    sign = o.get("dir", 1)
    if k == "windmill":
        v = exp(1j * t * sign) * o["R"]
        p = point(o)
        return [(p - d, p + d) for d in (v, v * 1j)]
    if "x1" not in o:
        return []
    a, b = point(o, "1"), point(o, "2")
    phase = t * 1.3 + o.get("ph", 0)
    if k == "slider":
        shift = 16 * math.sin(phase) * sign
        a, b = a + shift, b + shift
    if k == "swinger":
        b = a + (b - a) * exp(0.8j * sign * math.sin(phase))
    return [(a, b)]


def dot(a, b):
    return a.real * b.real + a.imag * b.imag


def nearest(p, a, b):
    v = b - a
    return clamp(dot(p - a, v) / (dot(v, v) or 1), 0, 1)


def contains(o, p):
    q = p - point(o)
    return 0 <= q.real <= o["w"] and -o["h"] <= q.imag <= 0


def hit(items, p, t):
    for o in reversed(items):
        for a, b in segments(o, t):
            if abs(p - a - nearest(p, a, b) * (b - a)) < 4:
                return o
        if o["k"] in RADII and abs(p - point(o)) < o["R"] + 1:
            return o
    return next((o for o in items if o["k"] == "goal" and contains(o, p)), None)


def bounds(items):
    pts = []
    for o in items:
        if "x1" in o:
            pts.extend((point(o, "1"), point(o, "2")))
        elif o["k"] == "goal":
            pts.extend((point(o), point(o) + complex(o["w"], -o["h"])))
        else:
            r = o["R"] * (1 + 1j)
            pts.extend((point(o) - r, point(o) + r))
    xs = [p.real for p in pts]
    ys = [p.imag for p in pts]
    return complex(min(xs), min(ys)), complex(max(xs), max(ys))


def transform(group, center, shift, scale):
    for o in group:
        for key in ("x", "y", "x1", "x2", "y1", "y2"):
            if key in o:
                c, d = (
                    (center.real, shift.real)
                    if key[0] == "x"
                    else (center.imag, shift.imag)
                )
                o[key] = c + (o[key] - c) * scale + d
        for key in ("R", "w", "h"):
            if key in o:
                o[key] = clamp(o[key] * scale, 0.1, 250 if key == "R" else 2000)


class Drop:
    __slots__ = ("p", "v", "grab", "cool", "seed", "hot", "previous", "degree", "bead", "drift")

    def __init__(self, p):
        self.p = self.previous = p
        self.v = 0j
        self.cool = self.hot = self.degree = 0
        self.grab = None
        self.seed = random.randrange(10000)
        self.bead = p
        self.drift = 0j


class Pool:
    def __init__(self):
        self.drops = []
        self.bonds = {}
        self.left, self.right, self.top = 0, 220, 115
        self.time = 0
        self.revision = 0
        self.show_beads = False
        self.nozzle = self.spout = None
        self.grip = None
        self.wake()

    def wake(self, pulling=False):
        if not pulling:
            self.resting = set()
            self.independent = set()
            self.free_anchor = None
            self.free_quiet = 0
        self.pulled = set()
        self.sleeping = False
        self.quiet = 0
        self.anchor = None


    def neighbors(self):
        links = defaultdict(list)
        for a, b in self.bonds:
            links[a].append(b)
            links[b].append(a)
        return links

    @staticmethod
    def connected(seeds, links):
        found = set(seeds)
        queue = list(found)
        for d in queue:
            for other in links[d]:
                if other not in found:
                    found.add(other)
                    queue.append(other)
        return found

    def grab(self, point):
        # Pin a small core. Keep the original reach for thin tips and edges.
        nearby = [d for d in self.drops if abs(d.p - point) < 8]
        held = [d for d in nearby if abs(d.p - point) < 5.5] or nearby
        if held and self.bonds:
            nearest = min(held, key=lambda d: abs(d.p - point))
            blob = self.connected([nearest], self.neighbors())
            held = [d for d in held if d in blob]
        for d in held:
            d.grab = d.p - point
        return held

    def spawn(self, p, n):
        self.wake()
        self.revision += 1
        for i in range(min(n, LIMIT - len(self.drops))):
            self.drops.append(
                Drop(
                    p
                    + exp(2.39996j * i) * (0.69 * math.sqrt(i) + 0.05 * random.random())
                )
            )

    def pour(self, p, first=False):
        """Emit a spaced pair with downward speed, including on a quick tap."""
        self.wake()
        self.revision += 1
        center = complex(clamp(p.real, self.left + 1.7, self.right - 1.7),
                         clamp(p.imag, 1, self.top))
        # A slowly changing tilt carries each row sideways as it falls.
        # Keep the two sides together to avoid spraying loose particles.
        t = self.time
        drift = .138 * math.sin(5.3*t) + .075 * math.sin(8.9*t + .6)
        radius = .67 + .055 * math.sin(7.4*t)
        # The previous row travels down between emissions. Bridge small
        # pointer movements without spraying extra drops across the screen.
        self.spout = center
        previous = self.nozzle
        self.nozzle = center
        if first:
            center -= 1.27j
        origin = center if first or previous is None else previous - 1.27j
        gap = abs(center - origin)
        if gap < .88 and previous is not None and not first:
            self.nozzle = origin
            return
        rows = math.ceil(gap / 1.85) if gap < 12 else 1
        for i in range(1, max(1, rows) + 1):
            source = origin + (center - origin) * (i / max(1, rows))
            for offset in (-radius, radius):
                if len(self.drops) >= LIMIT:
                    return
                d = Drop(source + offset)
                d.v = drift - 1.25j
                self.drops.append(d)

    def set_beads(self, enabled):
        if self.show_beads == enabled:
            return
        self.show_beads = enabled
        if enabled:
            for d in self.drops:
                d.bead, d.drift = d.p, 0j
            self.place_beads()

    def place_beads(self):
        """Filter bead movement separately so contacts never feed the solver."""
        cells = {}
        pairs = []
        for d in self.drops:
            if d.seed % 6 or d in self.resting:
                continue
            gap = d.p - d.bead
            if abs(gap) > 5:  # Follow a portal immediately.
                d.bead, d.drift = d.p, 0j
            else:
                d.drift = d.drift * .82 + d.v * .18
                d.bead += d.drift + (gap - d.drift) * .17
            offset = d.bead - d.p
            if abs(offset) > 1.15:
                d.bead = d.p + offset * (1.15 / abs(offset))
            d.bead = complex(clamp(d.bead.real, self.left+.7, self.right-.7),
                             clamp(d.bead.imag, .7, self.top))
            x, y = math.floor(d.bead.real / 2), math.floor(d.bead.imag / 2)
            for i in (x-1, x, x+1):
                for j in (y-1, y, y+1):
                    for other in cells.get((i,j), ()):
                        if abs(d.bead - other.bead) < 2.6:
                            pairs.append((d, other))
            cells.setdefault((x,y), []).append(d)
        # Separate contacts without bouncing. Corrections are positional
        # only, so touching beads cannot accelerate one another.
        for _ in range(5):
            for a, b in pairs:
                delta = a.bead - b.bead
                length = abs(delta)
                if length < 1.48:
                    shift = delta * (.5 * (1.48 / length - 1)) if length else .74
                    a.bead += shift
                    b.bead -= shift
                    if a.bead.imag < .7:
                        a.bead = complex(a.bead.real,.7)
                    if b.bead.imag < .7:
                        b.bead = complex(b.bead.real,.7)

    def tick(self, items, th, mouse, tool):
        self.time += 1 / 75
        if tool == "Pour" and len(self.drops) < LIMIT:
            self.pour(mouse)
        else:
            self.nozzle = self.spout = None
        if not self.drops:
            return
        held = [d for d in self.drops if d.grab is not None] if tool == "Grab" else []
        if held:
            # Constrain the grip as a group so the pointer never pulls part
            # of the patch through the floor or the walls.
            x = clamp(mouse.real, self.left + 1 - min(d.grab.real for d in held),
                      self.right - 1 - max(d.grab.real for d in held))
            y = clamp(mouse.imag, 1 - min(d.grab.imag for d in held),
                      self.top - max(d.grab.imag for d in held))
            target = complex(x, y)
            starting = self.grip is None
            if starting:
                start = held[0].p - held[0].grab
                if self.sleeping and abs(target - start) < 1e-6:
                    return
                self.grip = start
                self.grip_speed = 0j
            links = self.neighbors()
            pulled = self.connected(held, links)
            if starting and not self.sleeping:
                self.independent = set(self.drops) - pulled - self.resting
                self.free_anchor = None
                self.free_quiet = 0
            if self.sleeping:
                self.resting = set(self.drops) - pulled
            else:
                self.resting.difference_update(pulled)
                self.independent.difference_update(pulled)
            diff = target - self.grip
            self.grip_speed = self.grip_speed * .43 + diff * .235
            if abs(diff) > 2.4:
                # Translate the grabbed patch together. Simulate only the
                # last step so a long pointer jump cannot launch the slime.
                self.grip_speed = diff * (1.25 / abs(diff))
                shift = diff - self.grip_speed
                # Spread the pull outward through the strand. Each layer
                # can trail until its links are taut, then follows the pull.
                direction = shift / abs(shift)
                travel = dict.fromkeys(held, abs(shift))
                pending = held.copy()
                for d in pending:
                    distance = travel[d]
                    for other in links[d]:
                        if other in travel:
                            continue
                        slack = max(0, 2.65 - abs(other.p - d.p))
                        travel[other] = distance - min(slack, distance * .28)
                        pending.append(other)
                for d, distance in travel.items():
                    offset = direction * distance
                    d.p += offset
                    d.bead += offset
                self.grip = target
            else:
                # Smooth small, uneven mouse samples without overshooting.
                next_grip = self.grip + self.grip_speed
                self.grip = complex(
                    clamp(next_grip.real, min(x, self.grip.real), max(x, self.grip.real)),
                    clamp(next_grip.imag, min(y, self.grip.imag), max(y, self.grip.imag)),
                )
        else:
            self.grip = None
        # Empty presses must follow the same settling schedule as idle frames.
        poking = tool == "Poke" and any(abs(d.p - mouse) < 6 for d in self.drops)
        interactive = bool(held) or self.spout is not None or poking
        if interactive:
            self.wake(pulling=bool(held))
        self.pulled = pulled if held else set()
        resting = self.resting
        if self.sleeping:
            return
        self.revision += 1
        grid = {}
        # Limit free tension to keep dense piles stable on impact.
        # The full thickness range still controls viscosity and creep.
        # Share motion across the blob. Short links can shear easily, while
        # stretched strands develop tension before they can tear apart.
        visc = .10 + .08 * th
        free_stiffness = .055 + .065 * min(th, .6)
        grip_stiffness = .055 + .065 * th
        creep = .034 - .024 * th
        free_limit = 4 + 1.5 * min(th, .6)
        grip_limit = 6 + 2 * th
        broken = []
        for pair, rest in self.bonds.items():
            a, b = pair
            if a in resting:
                continue
            pulling = a in self.pulled
            limit = grip_limit if pulling else free_limit
            delta = b.p - a.p
            length = abs(delta)
            if length > limit or a.hot > 0 or b.hot > 0:
                broken.append(pair)
                a.degree -= 1
                b.degree -= 1
                continue
            force = (b.v - a.v) * visc
            if length > rest:
                stretch = length - rest
                stiffness = grip_stiffness if pulling else free_stiffness
                tension = stiffness + (.135 if pulling else .055) * min(1, stretch)
                if pulling and stretch > 1.1:
                    tension += .12 * min(1, stretch - 1.1)
                force += delta * (tension * stretch / length)
            if length > 1.3 or rest > 1.3:
                self.bonds[pair] = max(1.3, min(2.1, rest + (length - rest) * creep))
            a.v += force
            b.v -= force
        for pair in broken:
            del self.bonds[pair]

        for d in self.drops:
            d.previous = d.p
            if d in resting:
                continue
            if d.cool > 0:
                d.cool -= 1
            if d.hot > 0:
                d.hot -= 1
            v = d.v * .993 - .022j
            if d.grab is not None and self.grip is not None:
                v = self.grip + d.grab - d.p
            if poking and abs(d.p - mouse) < 6:
                v += (d.p - mouse) * .18
            speed = abs(v)
            d.p += v if speed < 1.27 else v * (1.27 / speed)

        # Correct overlaps in position space. Do not add a second impulse to
        # velocity for each overlap: dense piles would feed energy into themselves.
        touched = set()
        contacts=[]
        for d in self.drops:
            x = math.floor(d.p.real / 1.5)
            cell = x + math.floor(d.p.imag / 1.5) * 262144
            p = d.p
            for offset in (-262145,-262144,-262143,-1,0,1,262143,262144,262145):
                neighbors = grid.get(cell + offset)
                if not neighbors:
                    continue
                for e in neighbors:
                    delta = p - e.p
                    length = abs(delta)
                    if self.independent and length < 1.5 and (d in self.independent) != (e in self.independent):
                        self.independent.clear()
                    if resting and length < 1.5:
                        if d in resting and e in resting:
                            continue
                        if d in resting or e in resting:
                            touched.add(d if d in resting else e)
                    if (length < 1.42 and d.degree < 6 and e.degree < 6
                            and not d.hot and not e.hot and (e,d) not in self.bonds):
                        self.bonds[e,d] = 1.3
                        d.degree += 1
                        e.degree += 1
                    if length < 1.5:
                        contacts.append((d,e))
                    if length < 1.30:
                        push = delta * (.40 * (1.30 / length - 1)) if length else .3
                        p += push
                        e.p -= push
            d.p = p
            grid.setdefault(cell,[]).append(d)
        if touched:
            self.anchor = None
            resting.difference_update(self.connected(touched, self.neighbors()))
        for d,e in reversed(contacts):
            delta=d.p-e.p
            length=abs(delta)
            if length < 1.30 and length:
                push = delta*(.45*(1.30/length-1))
                d.p+=push
                e.p-=push
        movement = 0.0
        for d in self.drops:
            if d.grab is not None and self.grip is not None:
                correction = self.grip + d.grab - d.p
                d.p += correction * .94
            travel = d.p - d.previous
            speed = abs(travel)
            if speed > 1.5:
                travel *= 1.5 / speed
                d.p = d.previous + travel
            d.v = travel if speed > .1 else travel * .83
            if not items:
                if speed > 1.45 or not (1 <= d.p.imag <= self.top and self.left+1 <= d.p.real <= self.right-1):
                    self.boundary(d, th)
                    movement += abs(d.p - d.previous)
                else:
                    movement += speed
        count = len(self.drops)
        portals = {}
        for o in items:
            k = o["k"]
            if k in ("sponge","magnet","fan"):
                center = point(o)
            if k == "portal":
                ports = portals.setdefault(o["pid"], [])
                ports.append(o)
                if len(ports) == 2:
                    for src, dst in (ports, ports[::-1]):
                        entry, exit_point = point(src), point(dst)
                        for d in self.drops:
                            if d not in resting and d.cool <= 0 and abs(d.p - entry) < src["R"] * 0.8:
                                d.p = exit_point + (d.p - entry) * 0.65
                                d.cool = 38
            elif k == "sponge":
                self.drops = [d for d in self.drops if abs(d.p - center) > o["R"]]
            elif k == "magnet":
                for d in self.drops:
                    if d in resting:
                        continue
                    v = center - d.p
                    if 0 < abs(v) < o["R"] * 5:
                        d.v += (
                            v
                            / abs(v)
                            * 0.38
                            * o.get("dir", 1)
                            * (1 - abs(v) / (o["R"] * 5))
                        )
            elif k == "fan":
                axis = complex(o["dx"], -o["dy"])
                for d in self.drops:
                    if d in resting:
                        continue
                    v = (d.p - center) / axis / o["R"]
                    if 0 < v.real < 21 and abs(v.imag) < 2.5 + v.real * 0.25:
                        d.v += axis * 0.42 * (1 - v.real / 21)
            else:
                for (a, b), (prev, end) in zip(
                    segments(o, self.time), segments(o, self.time - 1 / 75)
                ):
                    self.collide(o, a, b, a - prev, b - end)
        if count != len(self.drops):
            live = set(self.drops)
            for a,b in list(self.bonds):
                if a not in live or b not in live:
                    del self.bonds[a,b]
                    a.degree -= 1
                    b.degree -= 1
        if items:
            for d in self.drops:
                self.boundary(d, th)
                movement += abs(d.p - d.previous)

        if self.show_beads:
            self.place_beads()

        moving = any(o["k"] in ("swinger","windmill","slider") for o in items)
        changed = count != len(self.drops)
        if changed:
            self.independent.intersection_update(self.drops)
            resting.intersection_update(self.drops)
        # Let a separate falling blob finish settling even during a long drag.
        if self.independent and not moving:
            free = self.independent
            if sum(abs(d.p-d.previous) for d in free) > .052 * len(free):
                self.free_anchor = None
            elif self.free_anchor is None:
                self.free_anchor = {d:d.p for d in free}
                self.free_quiet = 0
            else:
                self.free_quiet += 1
                if self.free_quiet >= 16:
                    if self.settled(free, self.free_anchor):
                        resting.update(free)
                        free.clear()
                    self.free_anchor = None

        active_count = count - len(resting)
        if interactive or changed or movement > .052 * active_count or moving:
            self.anchor = None
        elif self.anchor is None:
            self.anchor = {d:d.p for d in self.drops if d not in resting}
            self.quiet = 0
        else:
            self.quiet += 1
            if self.quiet >= 16:
                self.sleeping = self.settled(self.anchor, self.anchor)
                self.anchor = None

    @staticmethod
    def settled(drops, anchor):
        drift = [abs(d.p - anchor[d]) for d in drops]
        if drift and (max(drift) >= 2.6 or sum(drift) >= .35 * len(drift)):
            return False
        for d in drops:
            d.v = 0j
        return True

    def boundary(self, d, th):
        x, y = d.p.real, d.p.imag
        if y < 1:
            d.v = complex(d.v.real * (0.7 - 0.32 * th), max(0, d.v.imag))
        if x < self.left + 1 or x > self.right - 1:
            d.v = complex(0, d.v.imag)
        if y < 1 or y > self.top or x < self.left+1 or x > self.right-1:
            d.p = complex(clamp(x, self.left + 1, self.right - 1), clamp(y, 1, self.top))
        speed = abs(d.v)
        if speed > 1.45:
            d.v *= 1.45 / speed

    def collide(self, o, a, b, va, vb):
        k = o["k"]
        r = 1.95 if k == "peg" else 2.25
        lo, hi = min(a.real, b.real) - 3, max(a.real, b.real) + 3
        low, high = min(a.imag, b.imag) - 3, max(a.imag, b.imag) + 3
        for d in self.drops:
            if d in self.resting or not (lo < d.p.real < hi and low < d.p.imag < high):
                continue
            t = nearest(d.p, a, b)
            offset = d.p - a - (b - a) * t
            dist = abs(offset)
            if dist >= r:
                continue
            n = offset / dist if dist else 1j
            d.p += n * (r - dist)
            motion = va + (vb - va) * t
            rel = d.v - motion
            incoming = min(0, dot(rel, n))
            d.v = motion + (rel - n * incoming) * 0.993
            if k in ("bounce", "peg"):
                d.v += n * (1.45 if k == "bounce" else -0.6 * incoming)
            elif k == "conveyor":
                d.v += (b - a) / (abs(b - a) or 1) * 0.33 * o.get("dir", 1)
            elif k == "heater":
                d.hot = 26
                d.v += random.uniform(-0.36, 0.36)
            elif k in ("freezer", "sticky"):
                d.v *= 0.015
                if k == "freezer":
                    d.p -= rel * 0.3
