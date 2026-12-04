# SC2 4.10 Linux (Base75689) from the public AI Arena image, plus Python, ffmpeg and OSMesa.
# We build FROM the public image and do not redistribute SC2 ourselves.

# alignmutex.so lets SC2 run under Rosetta on Apple Silicon (see alignmutex.c). gcc:13 is Debian bookworm, the
# same glibc as the image below. On real x86 it only passes calls through.
FROM gcc:13 AS alignmutex
COPY docker/alignmutex.c /src/
RUN gcc -O2 -shared -fPIC -o /src/alignmutex.so /src/alignmutex.c -ldl -lpthread

FROM aiarena/arenaclient-sc2:v0.8.0
COPY --from=alignmutex /src/alignmutex.so /opt/alignmutex/alignmutex.so
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-pip python3-venv ffmpeg libosmesa6 fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH SC2PATH=/root/StarCraftII SC2_MAPS=/maps
# SC2's shader cache, needed for --view render/minimap; the AI Arena image leaves it out. Only fetched with
# --build-arg ACCEPT_BLIZZARD_AI_LICENSE=yes: extracting it from Blizzard's zip means accepting Blizzard's
# AI and Machine Learning License. Only this one file (~52 MB) is downloaded, using HTTP range requests.
ARG ACCEPT_BLIZZARD_AI_LICENSE=no
RUN if [ "$ACCEPT_BLIZZARD_AI_LICENSE" = "yes" ]; then \
      pip install --no-cache-dir remotezip \
      && python -c "from remotezip import RemoteZip; RemoteZip('http://blzdistsc2-a.akamaihd.net/Linux/SC2.4.10.zip').extract('StarCraftII/Versions/Shaders41359/OpenGL2/baselineCache.bin', '/root', pwd=b'iagreetotheeula')" \
      && pip uninstall -y remotezip; \
    fi
COPY pyproject.toml /src/
COPY sc2replayer /src/sc2replayer
RUN pip install --no-cache-dir /src
WORKDIR /work
ENTRYPOINT ["sc2replayer"]
