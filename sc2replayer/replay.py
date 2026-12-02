"""Play a replay through the SC2 API and yield observations."""
import re
from dataclasses import dataclass
from pathlib import Path

from s2clientprotocol import common_pb2, sc2api_pb2 as sc_pb

from .sc2proc import SC2


def find_map(maps_dir, local_map_path, map_name):
    """The .SC2Map for a replay: by the file name the replay recorded, else by its display name."""
    maps_dir = Path(maps_dir)
    files = list(maps_dir.rglob("*.SC2Map"))
    want = Path(local_map_path.replace("\\", "/")).name.lower()
    for f in files:
        if f.name.lower() == want:
            return f
    key = re.sub(r"[^a-z0-9]", "", map_name.lower())
    close = [f for f in files if re.sub(r"[^a-z0-9]", "", f.stem.lower()).startswith(key)]
    if close:
        return sorted(close)[-1]
    raise SystemExit(f"Map {want or map_name!r} not found in {maps_dir} ({len(files)} .SC2Map files there). "
                     f"Pass --maps with the folder that holds it.")


@dataclass
class UnitType:
    name: str
    minerals: int
    gas: int
    food: float
    is_structure: bool
    is_worker: bool


WORKERS = {"SCV", "Probe", "Drone", "MULE"}


class ReplaySession:
    """One replay loaded in SC2. `observations()` steps through it."""

    def __init__(self, replay_path, maps_dir, render=None, minimap=None, player=0, log_path=None):
        """player 0 observes both sides with everything visible; 1 or 2 gives that player's vision (fog)."""
        self.replay_data = Path(replay_path).read_bytes()
        self.sc2 = SC2(render=bool(render or minimap), log_path=log_path)
        try:
            self.info = self.sc2.call(replay_info=sc_pb.RequestReplayInfo(replay_data=self.replay_data)).replay_info
            self.map_file = find_map(maps_dir, self.info.local_map_path, self.info.map_name)
            opts = sc_pb.InterfaceOptions(raw=True, score=True)
            if render or minimap:
                w, h = render or minimap
                opts.render.resolution.x, opts.render.resolution.y = w, h
                mw, mh = minimap or (64, 64)
                opts.render.minimap_resolution.x, opts.render.minimap_resolution.y = mw, mh
            self.sc2.call(start_replay=sc_pb.RequestStartReplay(
                replay_data=self.replay_data, map_data=self.map_file.read_bytes(), options=opts,
                observed_player_id=player, realtime=False))
            self.game_info = self.sc2.call(game_info=sc_pb.RequestGameInfo()).game_info
            data = self.sc2.call(data=sc_pb.RequestData(unit_type_id=True)).data
            self.types = {}
            for t in data.units:
                attrs = set(t.attributes)
                self.types[t.unit_id] = UnitType(
                    name=t.name, minerals=t.mineral_cost, gas=t.vespene_cost, food=t.food_required,
                    is_structure=8 in attrs,  # Attribute.Structure
                    is_worker=t.name in WORKERS)
        except BaseException:
            self.sc2.close()
            raise
        self.names = {p.player_info.player_id: p.player_info.player_name for p in self.info.player_info}
        self.races = {p.player_id: p.race_actual for p in self.game_info.player_info}
        self.duration = self.info.game_duration_loops

    def move_camera(self, x, y):
        act = sc_pb.RequestObserverAction()
        act.actions.add().camera_move.world_pos.CopyFrom(common_pb2.Point2D(x=x, y=y))
        self.sc2.call(obs_action=act)

    def observations(self, step, start=0, end=None, before_step=None):
        """Yield observations every `step` game loops from `start` to `end`. `before_step(obs)` runs after each
        observation is taken and before the game steps on (e.g. to move the camera)."""
        end = min(end or self.duration, self.duration)
        if start > 0:
            self.sc2.call(step=sc_pb.RequestStep(count=start))
        while True:
            obs = self.sc2.call(observation=sc_pb.RequestObservation()).observation
            yield obs
            loop = obs.observation.game_loop
            if obs.player_result or loop >= end:
                return
            if before_step:
                before_step(obs)
            st = self.sc2.call(step=sc_pb.RequestStep(count=step))
            if st.status != sc_pb.in_replay:
                return

    def close(self):
        self.sc2.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
