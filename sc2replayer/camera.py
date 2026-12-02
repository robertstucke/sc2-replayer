"""Where the camera looks. A director turns game activity into a (centre x, centre y, width in cells) per frame.

Modes (the --camera option):
  overview          the whole playable map, never moves
  fights            go to where the most damage is happening; back to the overview when it's quiet
  follow:N          follow player N's biggest group of army units (by supply); cuts when it moves far
  fixed:X,Y[,W]     a fixed point, W cells wide (default: --zoom)
"""
import math
from dataclasses import dataclass, field


@dataclass
class CameraConfig:
    mode: str = "overview"
    player: int = 1
    fixed: tuple = None
    zoom: float = 48.0           # cells across when zoomed in (2D view); the 3D view's own zoom is fixed
    min_zoom: float = 28.0
    fight_window: float = 5.0    # seconds: how long damage keeps counting (exponential decay time)
    min_hold: float = 4.0        # seconds: stay on a fight at least this long before cutting to another
    idle: float = 6.0            # seconds without a fight before going back to the overview / army
    pan: float = 0.12            # 0..1: how far the camera moves toward its target each frame (smoothing)
    threshold: float = 60.0      # damage (HP + shields, decayed) that counts as a fight


def parse_camera(spec, **kw):
    cfg = CameraConfig(**kw)
    if spec.startswith("follow:"):
        cfg.mode, cfg.player = "follow", int(spec.split(":")[1])
    elif spec.startswith("fixed:"):
        vals = [float(v) for v in spec.split(":")[1].split(",")]
        cfg.mode, cfg.fixed = "fixed", (vals[0], vals[1], vals[2] if len(vals) > 2 else cfg.zoom)
    elif spec in ("overview", "fights"):
        cfg.mode = spec
    else:
        raise SystemExit(f"Unknown --camera {spec!r}: overview, fights, follow:N or fixed:X,Y[,W]")
    return cfg


@dataclass
class Death:
    loop: int
    x: float
    y: float
    owner: int
    type_id: int
    radius: float


class Activity:
    """Damage and deaths between observations, from HP/shield changes and the API's dead_units list."""

    def __init__(self):
        self.last = {}       # tag -> (hp + shields, x, y, owner, type, radius)
        self.hits = []       # (loop, x, y, amount)
        self.deaths = []     # Death
        self.damaged = {}    # tag -> loop last damaged (for flashes)

    def update(self, obs, types):
        loop = obs.observation.game_loop
        raw = obs.observation.raw_data
        now = {}
        for u in raw.units:
            if u.owner not in (1, 2):
                continue
            hp = u.health + u.shield
            now[u.tag] = (hp, u.pos.x, u.pos.y, u.owner, u.unit_type, u.radius)
            before = self.last.get(u.tag)
            if before and hp < before[0] - 0.5:
                self.hits.append((loop, u.pos.x, u.pos.y, before[0] - hp))
                self.damaged[u.tag] = loop
        for tag in raw.event.dead_units:
            if tag in self.last:
                hp, x, y, owner, t, r = self.last[tag]
                self.deaths.append(Death(loop, x, y, owner, t, r))
                ut = types.get(t)
                value = (ut.minerals + ut.gas) if ut else 50
                self.hits.append((loop, x, y, max(hp, 20) + value))
        self.last = now
        horizon = loop - 22.4 * 30
        self.hits = [h for h in self.hits if h[0] > horizon]
        self.deaths = [d for d in self.deaths if d.loop > loop - 22.4 * 5]
        self.damaged = {t: l for t, l in self.damaged.items() if l > loop - 22.4}


class Director:
    def __init__(self, cfg, playable, fps, loops_per_frame):
        self.cfg = cfg
        (x0, y0), (x1, y1) = playable
        self.overview = ((x0 + x1) / 2, (y0 + y1) / 2, max(x1 - x0, y1 - y0))
        self.bounds = playable
        self.loops_per_frame = loops_per_frame
        self.cam = list(self.overview if cfg.mode != "fixed" else cfg.fixed)
        self.target = tuple(self.cam)
        self.target_since = 0
        self.last_fight = -10**9
        self.last_loop = None

    def _clamp(self, cx, cy, w):
        (x0, y0), (x1, y1) = self.bounds
        w = min(w, self.overview[2])
        h = w / 2
        return (min(max(cx, x0 + h), x1 - h) if x1 - x0 > w else (x0 + x1) / 2,
                min(max(cy, y0 + h), y1 - h) if y1 - y0 > w else (y0 + y1) / 2, w)

    def _fight(self, loop, activity):
        """(x, y, width, heat) of the hottest fight, or None."""
        tau = self.cfg.fight_window * 22.4
        pts = [(x, y, a * math.exp(-(loop - l) / tau)) for l, x, y, a in activity.hits]
        pts = [p for p in pts if p[2] > 1]
        if not pts:
            return None
        bins = {}
        for x, y, w in pts:
            k = (int(x // 12), int(y // 12))
            bins[k] = bins.get(k, 0) + w
        # Sum each bin with its neighbours, so a fight on a bin edge isn't split.
        best = max(bins, key=lambda k: sum(bins.get((k[0] + i, k[1] + j), 0) for i in (-1, 0, 1) for j in (-1, 0, 1)))
        bx, by = best[0] * 12 + 6, best[1] * 12 + 6
        near = [(x, y, w) for x, y, w in pts if abs(x - bx) < 18 and abs(y - by) < 18]
        heat = sum(w for _, _, w in near)
        if heat < self.cfg.threshold:
            return None
        cx = sum(x * w for x, _, w in near) / heat
        cy = sum(y * w for _, y, w in near) / heat
        spread = math.sqrt(sum(((x - cx) ** 2 + (y - cy) ** 2) * w for x, y, w in near) / heat)
        width = min(max(self.cfg.min_zoom, spread * 4 + 16), self.cfg.zoom * 1.5)
        return cx, cy, width, heat

    def _army(self, obs, types, player):
        """Centre of player's biggest group of army units, by supply (workers if they have no army, then
        anything they own). Sticks with the group the camera is on unless another is clearly bigger."""
        mine = [(u, types.get(u.unit_type)) for u in obs.observation.raw_data.units if u.owner == player]
        mine = [(u, t) for u, t in mine if t and not t.name.startswith("Beacon")]
        army = [(u.pos.x, u.pos.y, t.food) for u, t in mine if not t.is_structure and not t.is_worker and t.food > 0]
        pts = army or [(u.pos.x, u.pos.y, 1) for u, t in mine if t.is_worker] or [(u.pos.x, u.pos.y, 1) for u, _ in mine]
        if not pts:
            return None
        R2 = 12 ** 2

        def group(cx, cy):
            g = [(x, y, w) for x, y, w in pts if (x - cx) ** 2 + (y - cy) ** 2 < R2]
            return sum(w for *_, w in g), g

        best_w, best = max((group(x, y) for x, y, _ in pts), key=lambda r: r[0])
        here_w, here = group(self.cam[0], self.cam[1])
        if here and here_w >= 0.7 * best_w:
            best_w, best = here_w, here
        return (sum(x * w for x, _, w in best) / best_w, sum(y * w for _, y, w in best) / best_w)

    def update(self, obs, types, activity):
        """Advance one frame; returns the camera (cx, cy, width)."""
        cfg, loop = self.cfg, obs.observation.game_loop
        target = self.target
        if cfg.mode == "overview":
            target = self.overview
        elif cfg.mode == "fixed":
            target = cfg.fixed
        elif cfg.mode == "follow":
            army = self._army(obs, types, cfg.player)
            target = (army[0], army[1], cfg.zoom) if army else self.overview
        elif cfg.mode == "fights":
            fight = self._fight(loop, activity)
            held = (loop - self.target_since) / 22.4 >= cfg.min_hold
            if fight:
                self.last_fight = loop
                x, y, w, _ = fight
                near = math.hypot(x - target[0], y - target[1]) < target[2] / 2
                if near or held or target == self.overview:
                    if not near:
                        self.target_since = loop
                    target = (x, y, w)
            elif (loop - self.last_fight) / 22.4 > cfg.idle and held:
                target = self.overview
        target = self._clamp(*target)
        self.target = target
        # Smooth pan; zooming out to a far target first and in again reads better than a long slide.
        # `pan` is per video frame; scale it by the loops since the last update so --still (which steps further
        # between updates) ends up where the video would be.
        frames = 1 if self.last_loop is None else max(1, loop - self.last_loop) / self.loops_per_frame
        self.last_loop = loop
        k = 1 - (1 - cfg.pan) ** frames
        dist = math.hypot(target[0] - self.cam[0], target[1] - self.cam[1])
        if dist > self.cam[2] * 1.5 and cfg.mode == "fights":
            k = max(k, 0.35)
        if cfg.mode == "follow" and dist > max(self.cam[2], target[2]) * 1.25:
            k = 1  # cut to a far-away group, like a player jumping the camera, instead of sliding across the map
        for i in range(3):
            self.cam[i] += (target[i] - self.cam[i]) * k
        return tuple(self.cam)
