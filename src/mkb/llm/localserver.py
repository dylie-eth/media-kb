"""Start, health-check and stop `mlx_vlm.server` for the `local` target. Reuses a server already listening."""

from __future__ import annotations

import os
import shutil
import signal
import socket
import sys
import time
import urllib.request
from pathlib import Path
from typing import IO

from mkb.core.errors import ProviderUnavailable
from mkb.llm.client import LOCAL_PORT


def _listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


class LocalServer:
    def __init__(
        self, model: str, log_dir: Path, port: int = LOCAL_PORT, ready_timeout_s: float = 300
    ) -> None:
        self.model, self.port, self.timeout = model, port, ready_timeout_s
        self.log_path = log_dir / "mlx_vlm.server.log"
        self._pid: int | None = None
        self._log: IO[bytes] | None = None

    def __enter__(self) -> LocalServer:
        if _listening(self.port):
            return self  # already-running server: use it, leave it running
        if shutil.which("mlx_vlm.server") is None and sys.platform != "darwin":
            raise ProviderUnavailable("the local llm target needs Apple Silicon + the mac extra (mlx-vlm)")
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = self.log_path.open("ab")
        argv = [
            sys.executable,
            "-m",
            "mlx_vlm.server",
            "--model",
            self.model,
            "--port",
            str(self.port),
            "--host",
            "127.0.0.1",
        ]
        self._pid = os.posix_spawn(
            argv[0],
            argv,
            os.environ,
            file_actions=[
                (os.POSIX_SPAWN_DUP2, self._log.fileno(), 1),
                (os.POSIX_SPAWN_DUP2, self._log.fileno(), 2),
            ],
            setsid=True,
        )
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=2):
                    return self
            except OSError:
                time.sleep(1.0)
        self.__exit__()
        raise ProviderUnavailable(
            f"mlx_vlm.server did not become ready in {self.timeout:.0f}s; see {self.log_path}"
        )

    def __exit__(self, *exc: object) -> None:
        if self._pid is not None:
            try:
                os.killpg(self._pid, signal.SIGTERM)
                os.waitpid(self._pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
            self._pid = None
        if self._log:
            self._log.close()
            self._log = None
