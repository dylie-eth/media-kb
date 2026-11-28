"""The one subprocess runner. Every external command goes through run()."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from mkb.core.errors import ItemError, NetworkError, ProviderUnavailable, classify


@dataclass(frozen=True, slots=True)
class Completed:
    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str


def run(
    argv: Sequence[str],
    *,
    timeout: float,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    check: bool = True,
    input_text: str | None = None,
) -> Completed:
    """Run argv in its own process group; kill the group on timeout or cancel.

    With check=True a non-zero exit becomes an ItemError via classify() on stderr.
    A missing binary is ProviderUnavailable (fatal for the run)."""
    full_env = {**os.environ, **env} if env else None
    try:
        proc = subprocess.Popen(
            list(argv),
            cwd=cwd,
            env=full_env,
            stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except FileNotFoundError as e:
        raise ProviderUnavailable(f"{argv[0]} not found on PATH") from e
    try:
        out, err = proc.communicate(input=input_text, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        _kill_group(proc)
        raise NetworkError(f"{argv[0]} timed out after {timeout:.0f}s") from e
    except BaseException:
        _kill_group(proc)
        raise
    done = Completed(tuple(argv), proc.returncode, out, err)
    if check and proc.returncode != 0:
        msg = (err.strip() or out.strip() or f"exit {proc.returncode}")[-2000:]
        err_obj: ItemError = classify(RuntimeError(f"{argv[0]}: {msg}"))
        raise err_obj
    return done


def _kill_group(proc: subprocess.Popen[str]) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()
