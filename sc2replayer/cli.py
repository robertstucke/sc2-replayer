"""sc2replayer: turn an SC2 4.10 replay into a video (runs inside the Docker image).

  sc2replayer REPLAY [-o OUT.mp4] [--maps DIR] [--view map|render|split|minimap] [--camera overview|fights|follow:N|fixed:X,Y[,W]]
  sc2replayer REPLAY --still 6:30 -o frame.png     # one frame, for trying options quickly
"""
import argparse
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from .camera import Activity, Director, parse_camera
from .draw import BG, TEAM, Hud, MapView, Terrain, fmt_clock, set_team_colors, top_bar
from .replay import ReplaySession
from .sc2proc import has_shaders
from .stats import PlayerStats

W, H = 1920, 1080


def clock(s):
    if s is None:
        return None
    m, _, sec = s.rpartition(":")
    return int((int(m or 0) * 60 + float(sec)) * 22.4)


def size(s):
    w, h = s.lower().split("x")
    return int(w), int(h)


def parse_args(argv=None):
    ap = argparse.ArgumentParser(prog="sc2replayer", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("replay")
    ap.add_argument("-o", "--out", help="output .mp4 (or .png with --still); default: next to the replay")
    ap.add_argument("--maps", default=os.environ.get("SC2_MAPS", "/maps"),
                    help="folder with the .SC2Map files (searched recursively; default $SC2_MAPS or /maps)")
    ap.add_argument("--view", choices=["map", "render", "split", "minimap"], default="map",
                    help="map: 2D map from unit data + side panel (default). render: SC2's own 3D graphics, full "
                         "screen, with a top bar and map inset. split: two 3D views side by side, each following "
                         "one player's army (ignores --camera). minimap: SC2's rendered minimap + side panel")
    cam = ap.add_argument_group("camera")
    cam.add_argument("--camera", default="overview", help="overview (default), fights, follow:N, fixed:X,Y[,W]")
    cam.add_argument("--zoom", type=float, default=48, help="cells across when zoomed in, map view (default 48)")
    cam.add_argument("--fight-window", type=float, default=5, help="seconds damage keeps counting (default 5)")
    cam.add_argument("--min-hold", type=float, default=4, help="seconds on a fight before cutting away (default 4)")
    cam.add_argument("--idle", type=float, default=6, help="quiet seconds before leaving a fight (default 6)")
    cam.add_argument("--pan", type=float, default=0.12, help="camera smoothing 0..1, higher = snappier (default 0.12)")
    cam.add_argument("--threshold", type=float, default=60, help="decayed damage that counts as a fight (default 60)")
    ap.add_argument("--speed", type=float, default=1,
                    help="game speed: 1 = real time, as played (default), 2 = twice as fast, ...")
    ap.add_argument("--fps", type=int, default=30,
                    help="video frame rate (default 30); capped at one frame per game loop (22.4 x speed)")
    ap.add_argument("--start", help="start at MM:SS")
    ap.add_argument("--end", help="stop at MM:SS")
    ap.add_argument("--still", help="write one PNG at MM:SS instead of a video")
    ap.add_argument("--fog", type=int, choices=[1, 2], help="show this player's fog of war (what their bot saw)")
    ap.add_argument("--render-res", type=size, default=(1280, 720), help="3D render resolution (default 1280x720)")
    ap.add_argument("--crf", type=int, default=20, help="x264 quality, lower = better (default 20)")
    ap.add_argument("--log", help="write SC2's log here")
    return ap.parse_args(argv)


class Ffmpeg:
    def __init__(self, out, fps, crf):
        self.p = subprocess.Popen(
            ["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
             "-r", f"{fps.numerator}/{fps.denominator}", "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
             "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)], stdin=subprocess.PIPE)

    def write(self, img):
        self.p.stdin.write(img.tobytes())

    def close(self):
        self.p.stdin.close()
        if self.p.wait():
            raise SystemExit("ffmpeg failed")


def image_of(data):
    if not data.data:
        return None
    mode = {24: "RGB", 32: "RGBA"}[data.bits_per_pixel]
    return Image.frombytes(mode, (data.size.x, data.size.y), data.data).convert("RGB")


def main(argv=None):
    a = parse_args(argv)
    replay = Path(a.replay)
    if a.view in ("render", "split", "minimap") and not has_shaders():
        sys.exit("--view render/split/minimap needs SC2's shader cache (Versions/Shaders*/OpenGL2/baselineCache.bin), "
                 "which the AI Arena image leaves out. See the README.")
    still = clock(a.still)
    out = Path(a.out) if a.out else replay.with_suffix(".png" if still is not None else ".mp4")
    # One frame every N game loops. SC2 runs 22.4 loops per second, so at low speeds every loop gets a frame and
    # the frame rate drops to 22.4 x speed (22.4 fps at real time) to keep the speed exact.
    loops_per_frame = max(1, round(a.speed * 22.4 / a.fps))
    fps = Fraction(224, 10) * Fraction(a.speed).limit_denominator(100) / loops_per_frame
    start = clock(a.start) or 0
    end = clock(a.end)
    if still is not None:
        # Run up to the still with a few seconds of lead-in, so fights, deaths and the camera have history.
        start, end = max(0, still - int(22.4 * 12)), still

    stats = PlayerStats(replay)
    set_team_colors(stats.colors)
    if a.view == "split":
        return split(a, replay, out, stats, still, start, end, fps, loops_per_frame)
    render = a.render_res if a.view == "render" else None
    minimap = (512, 512) if a.view == "minimap" else None
    t0 = time.time()
    with ReplaySession(replay, a.maps, render=render, minimap=minimap, player=a.fog or 0,
                       log_path=a.log) as s:
        terrain = Terrain(s.game_info)
        cfg = parse_camera(a.camera, zoom=a.zoom, fight_window=a.fight_window, min_hold=a.min_hold, idle=a.idle,
                           pan=a.pan, threshold=a.threshold)
        if a.view == "render":
            cfg.zoom = cfg.min_zoom = 24  # SC2's game camera shows about this many cells; it can't zoom out
        director = Director(cfg, terrain.playable, fps, loops_per_frame)
        activity = Activity()
        mapview = MapView(terrain, s.types, H)
        inset_view = MapView(terrain, s.types, 300)
        hud = Hud(s, stats, W - H, H)
        print(f"{s.info.map_name} ({s.map_file.name}), {fmt_clock(s.duration)}, "
              f"{' vs '.join(s.names.get(p, '?') for p in (1, 2))}; view {a.view}, camera {a.camera}, "
              f"speed {a.speed:g}x, {float(fps):.1f} fps, a frame every {loops_per_frame} game loops", flush=True)
        writer = None if still is not None else Ffmpeg(out, fps, a.crf)
        cam = director.overview
        frames = 0

        def before_step(obs):
            if a.view == "render":
                s.move_camera(cam[0], cam[1])

        step = loops_per_frame if still is None else 22
        for obs in s.observations(step, start=start, end=end, before_step=before_step):
            loop = obs.observation.game_loop
            activity.update(obs, s.types)
            cam = director.update(obs, s.types, activity)
            if still is not None and loop < still:
                continue
            frame = Image.new("RGB", (W, H), BG)
            if a.view == "map":
                frame.paste(mapview.draw(obs, cam, activity, show_fog=bool(a.fog)), (0, 0))
                frame.paste(hud.draw(obs), (H, 0))
                _label(frame, s, loop, a)
            elif a.view == "minimap":
                mm = image_of(obs.observation.render_data.minimap)
                if mm:
                    # SC2 pads the minimap to a square with white; make that the background colour.
                    a_ = np.asarray(mm).copy()
                    a_[(a_ > 250).all(-1)] = BG
                    frame.paste(Image.fromarray(a_).resize((H, H), Image.LANCZOS), (0, 0))
                frame.paste(hud.draw(obs), (H, 0))
                _label(frame, s, loop, a)
            else:
                img = image_of(obs.observation.render_data.map)
                if img:
                    frame.paste(img.resize((W, H), Image.LANCZOS), (0, 0))
                top_bar(frame, s, stats, obs)
                inset = inset_view.draw(obs, director.overview, activity, inset=False)
                camera_box(inset, director.overview, cam, (255, 255, 255))
                frame.paste(inset, (12, H - 312))
            if still is not None:
                frame.save(out)
                break
            writer.write(frame)
            frames += 1
            if frames % 300 == 0:
                el = time.time() - t0
                print(f"  {fmt_clock(loop)} / {fmt_clock(end or s.duration)}  {frames} frames  "
                      f"{frames / el:.1f} fps", flush=True)
        if writer:
            writer.close()
    print(f"wrote {out} ({frames} frames, {time.time() - t0:.0f}s)" if still is None else f"wrote {out}")


def camera_box(mini, overview, cam, color):
    """Outline on a whole-map image (drawn from `overview`) of what SC2's 3D camera at `cam` shows."""
    d = ImageDraw.Draw(mini)
    ow = overview[2]
    sc = mini.width / ow
    ox, oy = overview[0] - ow / 2, overview[1] + ow / 2
    # The game camera shows about 24 x 14 cells around its target (more at the top: it is tilted).
    d.rectangle([(cam[0] - 12 - ox) * sc, (oy - cam[1] - 7) * sc, (cam[0] + 12 - ox) * sc,
                 (oy - cam[1] + 7) * sc], outline=color, width=2)


SPLIT_VIEW = (952, 536)  # each player's 3D view in the split layout, rendered at this size (16:9)


def split(a, replay, out, stats, still, start, end, fps, loops_per_frame):
    """Two SC2s play the replay in lockstep, each camera following one player's army; frames side by side."""
    t0 = time.time()
    pool = ThreadPoolExecutor(2)
    logs = [f"{a.log}.{pid}" if a.log else None for pid in (1, 2)]
    # Start them one after the other: two SC2s loading a replay at the same moment often crash one of them.
    sessions = []
    try:
        for log in logs:
            sessions.append(ReplaySession(replay, a.maps, render=SPLIT_VIEW, player=0, log_path=log))
    except BaseException:
        for sess in sessions:
            sess.close()
        raise
    try:
        s = sessions[0]
        terrain = Terrain(s.game_info)
        directors = []
        for pid in (1, 2):
            cfg = parse_camera(f"follow:{pid}", zoom=24, pan=a.pan)
            cfg.min_zoom = 24  # SC2's game camera shows about this many cells; it can't zoom out
            directors.append(Director(cfg, terrain.playable, fps, loops_per_frame))
        overview = directors[0].overview
        activity = Activity()
        hud = Hud(s, stats, W, H)
        mini_size = H - 596 - 16
        mini_view = MapView(terrain, s.types, mini_size)
        print(f"{s.info.map_name} ({s.map_file.name}), {fmt_clock(s.duration)}, "
              f"{' vs '.join(s.names.get(p, '?') for p in (1, 2))}; split view, speed {a.speed:g}x, "
              f"{float(fps):.1f} fps, a frame every {loops_per_frame} game loops", flush=True)
        writer = None if still is not None else Ffmpeg(out, fps, a.crf)
        cams = [d.overview for d in directors]

        def mover(i):
            return lambda obs: sessions[i].move_camera(cams[i][0], cams[i][1])

        step = loops_per_frame if still is None else 22
        gens = [sess.observations(step, start=start, end=end, before_step=mover(i)) for i, sess in enumerate(sessions)]
        frames = 0
        x_views = (4, W - 4 - SPLIT_VIEW[0])
        y_view = 52
        while True:
            obs_pair = list(pool.map(lambda g: next(g, None), gens))
            if None in obs_pair:
                break
            obs = obs_pair[0]
            loop = obs.observation.game_loop
            activity.update(obs, s.types)
            cams = [d.update(obs, s.types, activity) for d in directors]
            if still is not None and loop < still:
                continue
            frame = Image.new("RGB", (W, H), BG)
            d = ImageDraw.Draw(frame)
            for i, pid in enumerate((1, 2)):
                x = x_views[i]
                img = image_of(obs_pair[i].observation.render_data.map)
                if img:
                    frame.paste(img if img.size == SPLIT_VIEW else img.resize(SPLIT_VIEW, Image.LANCZOS), (x, y_view))
                d.rectangle([x - 2, y_view - 2, x + SPLIT_VIEW[0] + 1, y_view + SPLIT_VIEW[1] + 1],
                            outline=TEAM[pid], width=2)
            top_bar(frame, s, stats, obs)
            # Bottom: player 1's panel, the whole map with both cameras, player 2's panel.
            mini = mini_view.draw(obs, overview, activity, inset=False)
            for i, pid in enumerate((1, 2)):
                camera_box(mini, overview, cams[i], TEAM[pid])
            mx = (W - mini_size) // 2
            frame.paste(mini, (mx, 596))
            panel_w = mx - 48
            hud.block(d, obs, 1, 24, 600, panel_w - 24)
            hud.block(d, obs, 2, mx + mini_size + 24, 600, panel_w - 24)
            if still is not None:
                frame.save(out)
                break
            writer.write(frame)
            frames += 1
            if frames % 300 == 0:
                el = time.time() - t0
                print(f"  {fmt_clock(loop)} / {fmt_clock(end or s.duration)}  {frames} frames  "
                      f"{frames / el:.1f} fps", flush=True)
        if writer:
            writer.close()
    finally:
        for sess in sessions:
            sess.close()
        pool.shutdown()
    print(f"wrote {out} ({frames} frames, {time.time() - t0:.0f}s)" if still is None else f"wrote {out}")


def _label(frame, s, loop, a):
    from .draw import font, TEXT
    d = ImageDraw.Draw(frame, "RGBA")
    d.rectangle([0, 0, 420, 44], fill=(8, 10, 14, 190))
    d.text((14, 22), f"{fmt_clock(loop)}   {s.info.map_name}", fill=TEXT, font=font(22, True), anchor="lm")


if __name__ == "__main__":
    main()
