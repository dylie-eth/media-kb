"""The one subprocess runner. Every external command goes through run()."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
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


def stream(argv: Sequence[str], *, chunk: int, timeout: float) -> Iterator[bytes]:
    """Yield stdout in chunk-sized blocks (the last may be short), for output too large to hold.

    Same contract as run(): own process group, killed on timeout, early close, or cancel; a
    non-zero exit becomes an ItemError; a missing binary is ProviderUnavailable."""
    with tempfile.TemporaryFile() as err:
        try:
            proc = subprocess.Popen(
                list(argv),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=err,
                start_new_session=True,
            )
        except FileNotFoundError as e:
            raise ProviderUnavailable(f"{argv[0]} not found on PATH") from e
        assert proc.stdout is not None
        deadline = time.monotonic() + timeout
        try:
            while block := proc.stdout.read(chunk):
                if time.monotonic() > deadline:
                    raise NetworkError(f"{argv[0]} timed out after {timeout:.0f}s")
                yield block
            proc.wait(timeout=max(1.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as e:
            raise NetworkError(f"{argv[0]} timed out after {timeout:.0f}s") from e
        finally:
            if proc.poll() is None:
                _kill_group(proc)
            proc.stdout.close()
        if proc.returncode != 0:
            err.seek(0)
            msg = (err.read().decode(errors="replace").strip() or f"exit {proc.returncode}")[-2000:]
            raise classify(RuntimeError(f"{argv[0]}: {msg}"))


def _kill_group(proc: subprocess.Popen[str] | subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()
