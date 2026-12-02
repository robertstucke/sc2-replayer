"""Per-player economy (bank, income, supply, losses) from the replay's tracker events, every ~10 s, both players.
The API only gives these for the observed player, so the HUD takes them from here to stay symmetric."""
import bisect
import importlib.util
import re
from pathlib import Path

import mpyq
import s2protocol


def _protocol(build):
    """s2protocol's module for this build (or the nearest earlier one), loaded from its file: the package's own
    loader uses `imp`, which Python 3.12 removed."""
    folder = Path(s2protocol.__file__).parent / "versions"
    builds = sorted(int(m.group(1)) for p in folder.iterdir() if (m := re.fullmatch(r"protocol(\d+)\.py", p.name)))
    chosen = builds[max(0, bisect.bisect_right(builds, build) - 1)]
    spec = importlib.util.spec_from_file_location(f"protocol{chosen}", folder / f"protocol{chosen}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PlayerStats:
    def __init__(self, replay_path):
        archive = mpyq.MPQArchive(str(replay_path))
        header = _protocol(75689).decode_replay_header(archive.header["user_data_header"]["content"])
        proto = _protocol(header["m_version"]["m_baseBuild"])
        self.series = {}  # player id -> ([game loops], [stats dicts])
        details = proto.decode_replay_details(archive.read_file("replay.details"))
        self.colors = {}  # player id -> (r, g, b), the colour SC2 shows for that player
        for i, p in enumerate(details["m_playerList"]):
            c = p["m_color"]
            self.colors[i + 1] = (c["m_r"], c["m_g"], c["m_b"])
        for e in proto.decode_replay_tracker_events(archive.read_file("replay.tracker.events")):
            if e["_event"] != "NNet.Replay.Tracker.SPlayerStatsEvent":
                continue
            s = e["m_stats"]
            row = dict(
                minerals=s["m_scoreValueMineralsCurrent"], gas=s["m_scoreValueVespeneCurrent"],
                mineral_income=s["m_scoreValueMineralsCollectionRate"],
                gas_income=s["m_scoreValueVespeneCollectionRate"],
                supply=s["m_scoreValueFoodUsed"] // 4096, supply_cap=s["m_scoreValueFoodMade"] // 4096,
                workers=s["m_scoreValueWorkersActiveCount"],
                army_value=s["m_scoreValueMineralsUsedCurrentArmy"] + s["m_scoreValueVespeneUsedCurrentArmy"],
                lost=(s["m_scoreValueMineralsLostArmy"] + s["m_scoreValueVespeneLostArmy"]
                      + s["m_scoreValueMineralsLostEconomy"] + s["m_scoreValueVespeneLostEconomy"]
                      + s["m_scoreValueMineralsLostTechnology"] + s["m_scoreValueVespeneLostTechnology"]),
                killed=(s["m_scoreValueMineralsKilledArmy"] + s["m_scoreValueVespeneKilledArmy"]
                        + s["m_scoreValueMineralsKilledEconomy"] + s["m_scoreValueVespeneKilledEconomy"]
                        + s["m_scoreValueMineralsKilledTechnology"] + s["m_scoreValueVespeneKilledTechnology"]),
            )
            loops, rows = self.series.setdefault(e["m_playerId"], ([], []))
            loops.append(e["_gameloop"])
            rows.append(row)

    def at(self, player, loop):
        """The latest stats for this player at or before this game loop, or None."""
        loops, rows = self.series.get(player, ([], []))
        i = bisect.bisect_right(loops, loop) - 1
        return rows[i] if i >= 0 else None
