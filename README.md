# sc2replayer

Turn StarCraft II replays (4.10 Linux, the version AI Arena uses) into MP4 videos. Runs SC2 headless in
Docker, reads every unit through the API and draws both players the same way.

`--view split`: one view per player, each following that player's army, with both players' stats and the map below.

![Split view: BigCheese and TheLAW side by side at 6:10](docs/split-view.jpg)

`--view render --camera follow:1`: SC2's own graphics, full screen, with a top bar and a map inset.

![Full-screen view following BigCheese's marines at 6:10](docs/render-view.jpg)

## Build

    docker build --platform linux/amd64 -t sc2replayer -f docker/Dockerfile .

Built `FROM aiarena/arenaclient-sc2` (pulled from Docker Hub); this repo ships no SC2 files.

## Run

    docker run --rm -v "$PWD":/work -v /path/to/maps:/maps:ro sc2replayer game.SC2Replay -o game.mp4
    docker run --rm -v "$PWD":/work -v /path/to/maps:/maps:ro sc2replayer game.SC2Replay --view split -o game.mp4

The image is amd64 only (SC2 4.10 for Linux is x86-64); on an ARM Mac add `--platform linux/amd64`, which runs
it emulated and several times slower. Docker's Rosetta emulation makes SC2 4.10 crash (SIGBUS) loading most
maps, because some of its mutexes are misaligned; the image preloads a small shim into SC2,
`docker/alignmutex.c`, that fixes this and does nothing on real x86. Videos play at real game speed (22.4 fps, one frame per game loop); use
your player's speed control, or `--speed` to render faster. `run.sh` is a dev runner that mounts this checkout's
code over the image's, so edits need no rebuild.

Memory: each SC2 that renders takes about 2 GB, so `--view split` (two of them) needs 4-5 GB free in Docker. If
SC2 is killed, sc2replayer says so; give Docker more memory or stop other SC2 containers.

| Option | |
|---|---|
| `--maps DIR` | folder with the `.SC2Map` files, searched recursively (default `$SC2_MAPS` or `/maps`) |
| `--view map\|render\|split\|minimap` | `map` (default): 2D map + side panel. `render` / `split` / `minimap`: SC2's own graphics (need the shader cache, see below). `split`: one 3D view per player, side by side, each following that player's army |
| `--camera overview\|fights\|follow:N\|fixed:X,Y[,W]` | whole map (default); jump to fights; follow player N's army; fixed point |
| `--zoom --fight-window --min-hold --idle --pan --threshold` | camera tuning (see `--help`) |
| `--speed 1 --fps 30` | 1 = real time (default), 2 = twice as fast; frame rate (at most 22.4 x speed) |
| `--start MM:SS --end MM:SS` | a clip |
| `--still MM:SS` | one PNG instead of a video, to try options quickly |
| `--fog 1\|2` | that player's vision only (what their bot saw) |

## SC2's own graphics (`--view render`, `--view split`, `--view minimap`)

The 4.10 Linux build renders real game frames in software (OSMesa) inside the container: `render` is the
game camera (about 24 cells across, so pair it with `--camera fights` or `follow:N`) with a top bar and a
whole-map inset; `split` runs two SC2s in lockstep, one camera per player, each following that player's biggest
group of army units (workers when there is no army), with both players' panels and a shared map below;
`minimap` is SC2's own minimap, scaled up, with the side panel. Graphics are SC2's lowest setting (no shadows):
the shader cache Blizzard ships for Linux has only those shaders.

All three need `Versions/Shaders41359/OpenGL2/baselineCache.bin`, which the AI Arena image leaves out. It is in
Blizzard's official `SC2.4.10.zip`, and extracting it means accepting Blizzard's AI
and Machine Learning License (linked from Blizzard's s2client-proto repository).
If you accept it, build with

    docker build --platform linux/amd64 --build-arg ACCEPT_BLIZZARD_AI_LICENSE=yes -t sc2replayer -f docker/Dockerfile .

which downloads only that file (~52 MB). Or mount an extracted copy at
`/root/StarCraftII/Versions/Shaders41359`.

Player colours follow the replay, so the HUD matches what SC2 draws.

## License

MIT (see `LICENSE`). This covers this repository's code only. StarCraft II and its shader cache are Blizzard's,
under Blizzard's own terms.
