#!/bin/sh
# Dev runner: the built image with this checkout's sc2replayer/ mounted over the installed package, so code
# changes need no rebuild. Paths are relative to this folder.
#   MAPS=/path/to/maps ./run.sh replays/game.SC2Replay --view split -o out/game.mp4
# A shader cache extracted to cache/StarCraftII/Versions/Shaders41359 (see the README) is mounted if present.
: "${MAPS:?set MAPS to the folder holding your .SC2Map files}"
SHADERS="$PWD/cache/StarCraftII/Versions/Shaders41359"
exec docker run --rm --platform linux/amd64 -v "$PWD":/work -v "$MAPS":/maps:ro \
  $( [ -d "$SHADERS" ] && echo -v "$SHADERS":/root/StarCraftII/Versions/Shaders41359:ro ) \
  -v "$PWD/sc2replayer":/opt/venv/lib/python3.11/site-packages/sc2replayer:ro sc2replayer "$@"
