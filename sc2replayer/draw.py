"""Draw frames: the 2D map view (terrain + units) for any camera rectangle, and the HUD around it."""
import math
from collections import Counter

import numpy as np
from PIL import Image, ImageDraw, ImageFont

TEAM = {1: (255, 80, 70), 2: (70, 150, 255)}  # replaced by the replay's own colours (set_team_colors)
TEAM_DARK = {pid: tuple(v * 2 // 5 for v in c) for pid, c in TEAM.items()}


def set_team_colors(colors):
    """Use the colours SC2 shows for each player, lightened enough to read on a dark background."""
    for pid, c in colors.items():
        TEAM[pid] = tuple(int(v + (255 - v) * 0.3) for v in c)
        TEAM_DARK[pid] = tuple(int(v * 0.45) for v in c)
TEXT, DIM, BG, LINE = (225, 228, 232), (140, 146, 155), (13, 16, 21), (48, 54, 64)
SS = 2  # supersampling for the map layer (Pillow draws without antialiasing)


def font(size, bold=False):
    for path in (f"/usr/share/fonts/truetype/dejavu/DejaVuSansMono{'-Bold' if bold else ''}.ttf",
                 "/System/Library/Fonts/SFNSMono.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    return ImageFont.load_default()


def grid(image_data):
    """An API ImageData as a numpy array indexed [y, x] (y = 0 at the south edge)."""
    w, h = image_data.size.x, image_data.size.y
    a = np.frombuffer(image_data.data, np.uint8)
    if image_data.bits_per_pixel == 1:
        a = np.unpackbits(a)[: w * h]
    return a.reshape(h, w)


def fmt_clock(loop):
    s = int(loop / 22.4)
    return f"{s // 60}:{s % 60:02d}"


def short(name):
    """A short label for a unit type: Marine -> Mrn, SiegeTankSieged -> STkS."""
    caps = [i for i, c in enumerate(name) if c.isupper()]
    if len(caps) <= 1:
        return name[:1] + "".join(c for c in name[1:] if c not in "aeiou")[:2]
    return "".join(name[i] + (name[i + 1] if i + 1 < len(name) and name[i + 1].islower() and n == 1 else "")
                   for n, i in enumerate(caps))[:4]


class Terrain:
    """The map's static ground, one pixel per cell, with north up."""

    def __init__(self, game_info):
        sr = game_info.start_raw
        height = grid(sr.terrain_height).astype(np.float32)
        path = grid(sr.pathing_grid) > 0
        place = grid(sr.placement_grid) > 0
        h = height / 255.0
        gy, gx = np.gradient(height)
        shade = np.clip(1.0 + (gx - gy) * 0.06, 0.55, 1.35)  # light from the north-west
        cliff = np.hypot(gx, gy) > 6
        ground = np.stack([48 + 70 * h, 52 + 70 * h, 46 + 58 * h], -1) * shade[..., None]
        rgb = np.where((path | place)[..., None], ground, np.stack([18 + 30 * h, 20 + 30 * h, 24 + 30 * h], -1))
        rgb[cliff & ~path] *= 0.6
        p0, p1 = sr.playable_area.p0, sr.playable_area.p1
        outside = np.ones(path.shape, bool)
        outside[p0.y:p1.y, p0.x:p1.x] = False
        rgb[outside] = BG
        self.rgb = np.flipud(np.clip(rgb, 0, 255).astype(np.uint8))
        self.h, self.w = path.shape
        self.playable = ((p0.x, p0.y), (p1.x, p1.y))

    def crop(self, cx, cy, width, size, creep=None, visibility=None):
        """The terrain under a square camera (centre, width in cells) as an image `size` px across."""
        rgb = self.rgb
        if creep is not None or visibility is not None:
            rgb = rgb.astype(np.float32)
            if creep is not None:
                c = np.flipud(creep > 0)[..., None]
                rgb = np.where(c, rgb * 0.55 + np.array([85, 40, 100]) * 0.45, rgb)
            if visibility is not None:
                v = np.flipud(visibility)[..., None]
                rgb = np.where(v == 0, rgb * 0.3, np.where(v == 1, rgb * 0.6, rgb))
            rgb = rgb.astype(np.uint8)
        img = Image.fromarray(rgb)
        x0, y0 = cx - width / 2, (self.h - cy) - width / 2
        return img.transform((size, size), Image.EXTENT, (x0, y0, x0 + width, y0 + width),
                             Image.BILINEAR, fillcolor=BG)


def neutral_style(name):
    n = name.lower()
    if "mineralfield" in n:
        return (110, 190, 255) if "rich" not in n else (240, 200, 90)
    if "geyser" in n:
        return (70, 200, 120)
    if "xelnagatower" in n:
        return (230, 230, 230)
    if "destructible" in n or "rock" in n or "debris" in n or "unbuildable" in n:
        return (110, 104, 96)
    return None


class MapView:
    """Draws the map, units and fights for a camera (cx, cy, width) into a square image."""

    def __init__(self, terrain, types, size):
        self.terrain, self.types, self.size = terrain, types, size
        self.label_font = font(11 * SS)

    def draw(self, obs, cam, activity, show_fog=False, inset=True):
        cx, cy, width = cam
        S = self.size * SS
        raw = obs.observation.raw_data
        creep = grid(raw.map_state.creep) if raw.map_state.creep.data else None
        vis = grid(raw.map_state.visibility) if show_fog and raw.map_state.visibility.data else None
        img = self.terrain.crop(cx, cy, width, S, creep, vis)
        d = ImageDraw.Draw(img, "RGBA")
        sc = S / width
        ox, oy = cx - width / 2, cy + width / 2

        def P(x, y):
            return (x - ox) * sc, (oy - y) * sc

        loop = obs.observation.game_loop
        units = list(raw.units)
        by_tag = {u.tag: u for u in units}
        types = self.types
        visible = [u for u in units if u.display_type in (1, 2)]  # Visible, Snapshot

        # Neutral: minerals, geysers, rocks, towers.
        for u in visible:
            if u.owner in (1, 2):
                continue
            t = types.get(u.unit_type)
            col = neutral_style(t.name) if t else None
            if not col:
                continue
            x, y = P(u.pos.x, u.pos.y)
            r = max(u.radius * sc * 0.85, 1.5)
            if "mineral" in t.name.lower():
                d.rounded_rectangle([x - r * 1.2, y - r * 0.6, x + r * 1.2, y + r * 0.6], r * 0.3, fill=col + (220,))
            else:
                d.ellipse([x - r, y - r, x + r, y + r], fill=col + (200,), outline=(0, 0, 0, 120))

        mine = [u for u in visible if u.owner in (1, 2) and types.get(u.unit_type)
                and not types[u.unit_type].name.startswith("Beacon")]
        structures = [u for u in mine if types[u.unit_type].is_structure]
        ground = [u for u in mine if not types[u.unit_type].is_structure and not u.is_flying]
        air = [u for u in mine if not types[u.unit_type].is_structure and u.is_flying]

        for u in structures:
            x, y = P(u.pos.x, u.pos.y)
            r = u.radius * sc * 0.9
            col, dark = TEAM[u.owner], TEAM_DARK[u.owner]
            alpha = 255 if u.build_progress >= 1 else 150
            d.rounded_rectangle([x - r, y - r, x + r, y + r], max(1, r * 0.2), fill=dark + (alpha,),
                                outline=col + (alpha,), width=max(1, int(sc * 0.12)))
            if u.build_progress < 1:
                d.rectangle([x - r, y + r - max(2, sc * 0.25), x - r + 2 * r * u.build_progress, y + r],
                            fill=col + (230,))

        # Attack lines: from each unit to what it is shooting at.
        for u in ground + air + structures:
            if u.engaged_target_tag and u.engaged_target_tag in by_tag:
                t = by_tag[u.engaged_target_tag]
                if t.owner != u.owner:
                    d.line([P(u.pos.x, u.pos.y), P(t.pos.x, t.pos.y)], fill=TEAM[u.owner] + (150,),
                           width=max(1, int(sc * 0.08)))

        for u in ground:
            self._unit(d, u, P(u.pos.x, u.pos.y), sc, loop, activity, air=False)
        for u in air:
            x, y = P(u.pos.x, u.pos.y)
            r = u.radius * sc
            d.ellipse([x - r * 0.8 + sc * 0.5, y - r * 0.4 + sc * 0.9, x + r * 0.8 + sc * 0.5, y + r * 0.4 + sc * 0.9],
                      fill=(0, 0, 0, 80))  # shadow
            self._unit(d, u, (x, y), sc, loop, activity, air=True)

        # Deaths: a fading cross where a unit died.
        for death in activity.deaths:
            age = (loop - death.loop) / 22.4
            if age > 3 or (death.x - ox) < -5 or (death.x - ox) > width + 5:
                continue
            x, y = P(death.x, death.y)
            r = max(death.radius * sc, 3 * SS)
            a = int(230 * (1 - age / 3))
            col = TEAM[death.owner]
            d.line([x - r, y - r, x + r, y + r], fill=col + (a,), width=max(2, int(sc * 0.15)))
            d.line([x - r, y + r, x + r, y - r], fill=col + (a,), width=max(2, int(sc * 0.15)))

        # Health bars for damaged units, labels when zoomed in.
        for u in structures + ground + air:
            hp_max = u.health_max + u.shield_max
            x, y = P(u.pos.x, u.pos.y)
            r = max(u.radius * sc, 2 * SS)
            if hp_max and u.health + u.shield < hp_max - 0.5 and u.build_progress >= 1:
                w = max(r * 2, 8 * SS)
                top = y - r - max(4 * SS, sc * 0.35)
                h = max(2 * SS, sc * 0.18)
                d.rectangle([x - w / 2, top, x + w / 2, top + h], fill=(0, 0, 0, 200))
                f = u.health / u.health_max if u.health_max else 0
                col = (90, 220, 90) if f > 0.6 else (240, 200, 60) if f > 0.3 else (240, 70, 60)
                d.rectangle([x - w / 2, top, x - w / 2 + w * (u.health / hp_max), top + h], fill=col)
                if u.shield_max:
                    d.rectangle([x - w / 2 + w * (u.health / hp_max), top,
                                 x - w / 2 + w * ((u.health + u.shield) / hp_max), top + h], fill=(90, 170, 255))
            if sc >= 18 * SS and not types[u.unit_type].is_worker:
                d.text((x, y), short(types[u.unit_type].name), fill=(255, 255, 255, 230), font=self.label_font,
                       anchor="mm")

        img = img.resize((self.size, self.size), Image.LANCZOS)
        (px0, py0), (px1, py1) = self.terrain.playable
        if inset and width < max(px1 - px0, py1 - py0) * 0.8:
            self._inset(img, obs, cam)
        return img

    def _unit(self, d, u, xy, sc, loop, activity, air):
        x, y = xy
        t = self.types[u.unit_type]
        r = max(u.radius * sc * (0.8 if t.is_worker else 1.0), 1.6 * SS)
        col = TEAM[u.owner]
        if t.is_worker:
            col = tuple(int(c * 0.75) for c in col)
        hit = activity.damaged.get(u.tag, -999) > loop - 6
        outline = (255, 255, 255, 255) if hit else (0, 0, 0, 160)
        if air:
            d.polygon([(x, y - r * 1.2), (x - r, y + r * 0.8), (x + r, y + r * 0.8)], fill=col + (255,),
                      outline=outline)
        else:
            d.ellipse([x - r, y - r, x + r, y + r], fill=col + (255,), outline=outline,
                      width=max(1, int(sc * (0.12 if hit else 0.06))))
        if u.display_type == 2:  # Snapshot (remembered, not seen)
            d.ellipse([x - r, y - r, x + r, y + r], fill=(0, 0, 0, 120))

    def _inset(self, img, obs, cam):
        """A small whole-map view with the camera's rectangle, in the bottom-left corner."""
        size = int(self.size * 0.24)
        (x0, y0), (x1, y1) = self.terrain.playable
        w = max(x1 - x0, y1 - y0)
        ccx, ccy = (x0 + x1) / 2, (y0 + y1) / 2
        mini = self.terrain.crop(ccx, ccy, w, size)
        d = ImageDraw.Draw(mini)
        s = size / w
        for u in obs.observation.raw_data.units:
            if u.owner in (1, 2) and u.display_type in (1, 2):
                t = self.types.get(u.unit_type)
                if not t or t.name.startswith("Beacon"):
                    continue
                x, y = (u.pos.x - (ccx - w / 2)) * s, ((ccy + w / 2) - u.pos.y) * s
                r = 2 if t.is_structure else 1
                d.rectangle([x - r, y - r, x + r, y + r], fill=TEAM[u.owner])
        cx, cy, cw = cam
        rx, ry = (cx - cw / 2 - (ccx - w / 2)) * s, ((ccy + w / 2) - (cy + cw / 2)) * s
        d.rectangle([rx, ry, rx + cw * s, ry + cw * s], outline=(255, 255, 255), width=2)
        d.rectangle([0, 0, size - 1, size - 1], outline=LINE, width=2)
        img.paste(mini, (10, self.size - size - 10))


def army_and_buildings(obs, types, player):
    army, buildings, workers = Counter(), Counter(), 0
    for u in obs.observation.raw_data.units:
        if u.owner != player or u.display_type not in (1, 2):
            continue
        t = types.get(u.unit_type)
        if not t or t.name.startswith("Beacon"):
            continue
        if t.is_structure:
            buildings[t.name] += 1
        elif t.is_worker:
            workers += 1
        elif t.food > 0 or t.minerals > 0:
            army[t.name] += 1
    return army, buildings, workers


class Hud:
    """The side panel: one block per player (same layout for both), then the army value / workers graph."""

    def __init__(self, session, stats, width, height):
        self.s, self.stats, self.w, self.h = session, stats, width, height
        self.f_name, self.f, self.f_small = font(26, True), font(18), font(15)
        self.history = {1: [], 2: []}

    def draw(self, obs):
        img = Image.new("RGB", (self.w, self.h), BG)
        d = ImageDraw.Draw(img)
        block = (self.h - 330) // 2
        for i, pid in enumerate((1, 2)):
            self.block(d, obs, pid, 24, 24 + i * block, self.w - 48)
        self._graph(d, obs, 24, self.h - 300, self.w - 24, self.h - 24)
        return img

    def block(self, d, obs, pid, x, y, width, army_lines=3):
        """One player's numbers, army and buildings, at (x, y), `width` wide. Returns the bottom y."""
        loop = obs.observation.game_loop
        types = self.s.types
        col = TEAM[pid]
        race = {1: "Terran", 2: "Zerg", 3: "Protoss"}.get(self.s.races.get(pid), "")
        d.text((x, y), self.s.names.get(pid, f"Player {pid}"), fill=col, font=self.f_name)
        d.text((x + width, y + 6), race, fill=DIM, font=self.f, anchor="ra")
        st = self.stats.at(pid, loop) if self.stats else None
        army, buildings, workers = army_and_buildings(obs, types, pid)
        value = sum((types_by_name(types)[n].minerals + types_by_name(types)[n].gas) * k for n, k in army.items())
        rows = []
        if st:
            rows.append(f"minerals {st['minerals']:>5}   gas {st['gas']:>5}   supply {st['supply']}/{st['supply_cap']}")
            rows.append(f"income {st['mineral_income']:>5} / {st['gas_income']:<4} per min   workers {workers}")
            rows.append(f"army value {value:>5}   killed {st['killed']:>5}   lost {st['lost']:>5}")
        else:
            rows.append(f"workers {workers}   army value {value}")
        for j, row in enumerate(rows):
            d.text((x, y + 44 + j * 26), row, fill=TEXT, font=self.f)
        yy = y + 44 + len(rows) * 26 + 12
        chars = max(20, int((width - 96) / (self.f_small.size * 0.6)))
        yy = self._counts(d, x, yy, "army", army, col, army_lines, chars)
        return self._counts(d, x, yy + 6, "buildings", buildings, DIM, 2, chars)

    def _counts(self, d, x, y, title, counts, col, limit, chars):
        line, lines = "", []
        for name, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            item = f"{n} {name}   "
            if len(line) + len(item) > chars:
                lines.append(line)
                line = ""
            line += item
        if line:
            lines.append(line)
        d.text((x, y), title, fill=DIM, font=self.f_small)
        for k, l in enumerate(lines[:limit] or ["-"]):
            d.text((x + 96, y + k * 20), l, fill=col, font=self.f_small)
        return y + max(1, min(limit, len(lines))) * 20

    def _graph(self, d, obs, x0, y0, x1, y1):
        loop = obs.observation.game_loop
        d.rectangle([x0, y0, x1, y1], outline=LINE)
        d.text((x0 + 10, y0 + 8), "army value (line)   workers x100 (dots)", fill=DIM, font=self.f_small)
        if not self.stats:
            return
        end = max(self.s.duration, 1)
        series = {pid: [(l, r) for l, r in zip(*self.stats.series.get(pid, ([], []))) if l <= loop] for pid in (1, 2)}
        top = max([r["army_value"] for s in series.values() for _, r in s]
                  + [r["workers"] * 100 for s in series.values() for _, r in s] + [1000])
        X = lambda l: x0 + 6 + (l / end) * (x1 - x0 - 12)  # noqa: E731
        Y = lambda v: y1 - 6 - v / top * (y1 - y0 - 40)  # noqa: E731
        for pid, s in series.items():
            pts = [(X(l), Y(r["army_value"])) for l, r in s]
            if len(pts) > 1:
                d.line(pts, fill=TEAM[pid], width=3)
            for l, r in s:
                x, y = X(l), Y(r["workers"] * 100)
                d.ellipse([x - 2, y - 2, x + 2, y + 2], fill=TEAM[pid])
        d.line([X(loop), y0 + 30, X(loop), y1], fill=LINE)


_by_name = {}


def types_by_name(types):
    if id(types) not in _by_name:
        _by_name[id(types)] = {t.name: t for t in types.values()}
    return _by_name[id(types)]


def top_bar(img, session, stats, obs):
    """An observer-style bar across the top of a full-screen view: both players' key numbers and the clock."""
    d = ImageDraw.Draw(img, "RGBA")
    W = img.width
    loop = obs.observation.game_loop
    d.rectangle([0, 0, W, 46], fill=(8, 10, 14, 200))
    f, fb = font(18), font(20, True)
    d.text((W / 2, 23), fmt_clock(loop), fill=TEXT, font=fb, anchor="mm")
    for pid, side in ((1, -1), (2, 1)):
        st = stats.at(pid, loop) if stats else None
        name = session.names.get(pid, f"P{pid}")
        nums = (f"{st['minerals']}m  {st['gas']}g  {st['supply']}/{st['supply_cap']}  "
                f"wk {st['workers']}  army {st['army_value']}") if st else ""
        if side < 0:
            d.text((W / 2 - 60, 23), f"{nums}    {name}", fill=TEAM[pid], font=f, anchor="rm")
        else:
            d.text((W / 2 + 60, 23), f"{name}    {nums}", fill=TEAM[pid], font=f, anchor="lm")
