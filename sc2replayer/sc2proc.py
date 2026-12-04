"""Start a headless SC2 (Linux 4.10) and talk to it over its websocket API."""
import os
import socket
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import websocket
from s2clientprotocol import sc2api_pb2 as sc_pb

SC2PATH = Path(os.environ.get("SC2PATH", "/root/StarCraftII"))
OSMESA = "/usr/lib/x86_64-linux-gnu/libOSMesa.so.8"
# Preloaded into SC2 only: lets it run under Docker's Rosetta emulation on Apple Silicon (docker/alignmutex.c).
ALIGNMUTEX = "/opt/alignmutex/alignmutex.so"


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def sc2_binary():
    versions = sorted((SC2PATH / "Versions").glob("Base*/SC2_x64"))
    if not versions:
        raise SystemExit(f"No SC2_x64 under {SC2PATH / 'Versions'}")
    return versions[-1]


def has_shaders():
    return any((SC2PATH / "Versions").glob("Shaders*/OpenGL2/baselineCache.bin"))


class SC2:
    """A running SC2 process and a connected client. Use as a context manager."""

    def __init__(self, render=False, log_path=None):
        self.port = _free_port()
        # Each SC2 gets its own temp folder: it writes the replay it is playing there, so two sharing one collide.
        self.temp = tempfile.mkdtemp(prefix="sc2-")
        binary = sc2_binary()
        args = [str(binary), "-listen", "127.0.0.1", "-port", str(self.port), "-displayMode", "0",
                "-dataDir", str(SC2PATH), "-tempDir", self.temp]
        if render:
            args += ["-osmesapath", OSMESA]
        # Extra SC2 flags for experiments, e.g. SC2_EXTRA_ARGS="-graphicsQuality high".
        import shlex
        args += shlex.split(os.environ.get("SC2_EXTRA_ARGS", ""))
        log = open(log_path, "w") if log_path else subprocess.DEVNULL
        env = dict(os.environ)
        if os.path.exists(ALIGNMUTEX):
            env["LD_PRELOAD"] = " ".join(filter(None, [ALIGNMUTEX, env.get("LD_PRELOAD")]))
        self.proc = subprocess.Popen(args, cwd=binary.parent, stdout=log, stderr=subprocess.STDOUT, env=env)
        self.ws = None
        for _ in range(180):
            if self.proc.poll() is not None:
                raise RuntimeError(f"SC2 exited with code {self.proc.returncode}")
            try:
                self.ws = websocket.create_connection(f"ws://127.0.0.1:{self.port}/sc2api", timeout=600)
                break
            except (ConnectionRefusedError, OSError, websocket.WebSocketException):
                time.sleep(1)
        if self.ws is None:
            self.close()
            raise RuntimeError("Could not connect to SC2")

    def call(self, **kw):
        try:
            self.ws.send_binary(sc_pb.Request(**kw).SerializeToString())
            data = self.ws.recv()
        except (websocket.WebSocketException, OSError):
            try:
                code = self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                raise RuntimeError(f"Lost the connection to SC2 during {list(kw)}") from None
            if code == -9:
                why = (" (killed: most likely out of memory). Each SC2 that renders needs about 2 GB; "
                       "--view split runs two.")
            elif code == -7:
                why = (" (SIGBUS: SC2 crashed, not out of memory). Under Docker's Rosetta emulation on Apple "
                       f"Silicon this happens when {ALIGNMUTEX} is missing; rebuild the image.")
            else:
                why = "."
            raise SystemExit(f"SC2 exited with code {code} during {list(kw)}{why}") from None
        resp = sc_pb.Response()
        resp.ParseFromString(data)
        if resp.error:
            raise RuntimeError(f"SC2 {list(kw)} failed: {list(resp.error)}")
        return resp

    def close(self):
        try:
            if self.ws:
                self.ws.close()
        finally:
            self.proc.kill()
            self.proc.wait()
            shutil.rmtree(self.temp, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
