"""Runs sift on a pretend Mac, for the browser tests."""

from __future__ import annotations

import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from tests.machine import DEMO_MARK


def pretend_environment(home: Path, scratch: Path) -> dict[str, str]:
    """Everything sift gets to see. Nothing is inherited, so no key can slip in."""
    return {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(home),
        "TMPDIR": str(scratch),
        "LANG": "en_US.UTF-8",
    }


# ------------------------------------------------------------------- checks ----

WHERE = """
from sift.quarantine import MANIFEST, OURS, native_bin
print(native_bin())
print(OURS / MANIFEST)
"""
"""Asks for the two places and no more. Quarantine.native() would create them."""


def stop_unless_pretend(home: Path, environment: dict[str, str], working_folder: Path) -> None:
    """Stop here if emptying the basket could reach anything but the demo home.

    Asked of the Python that will run sift, with the same HOME and working folder,
    because what matters is where sift would put things and not where we would.
    """
    if not (home / DEMO_MARK).is_file():
        raise SystemExit(f"Stopped: {home} is not a demo home, it has no {DEMO_MARK} file")

    answer = subprocess.run(
        [sys.executable, "-c", WHERE],
        env=environment,
        cwd=working_folder,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    # Links are followed, or a link inside the home could lead anywhere.
    trash, record_file = (Path(line).resolve() for line in answer)
    if not trash.is_relative_to(home):
        raise SystemExit(f"Stopped: the Trash is at {trash}, outside the demo home {home}")
    if not record_file.is_relative_to(home):
        raise SystemExit(f"Stopped: the record is at {record_file}, outside the demo home {home}")


# ------------------------------------------------------------- sift, running ----


@contextmanager
def sift_on(home: Path) -> Iterator[str]:
    """Run sift as if *home* were the whole Mac, and give back its address."""
    with tempfile.TemporaryDirectory(prefix="sift-scratch-") as scratch:
        # Empty, so there is no .env for sift to read a key from.
        working_folder = Path(scratch) / "empty"
        working_folder.mkdir()
        environment = pretend_environment(home, Path(scratch))
        stop_unless_pretend(home, environment, working_folder)

        port = _free_port()
        server = subprocess.Popen(
            [Path(sys.executable).parent / "sift", "--no-browser", "--port", str(port)],
            env=environment,
            cwd=working_folder,
            stdout=subprocess.DEVNULL,
        )
        try:
            address = f"http://127.0.0.1:{port}/"
            _wait_until_it_answers(server, address)
            yield address
        finally:
            server.terminate()
            server.wait(timeout=10)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _wait_until_it_answers(server: subprocess.Popen[bytes], address: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise SystemExit(f"sift stopped with code {server.returncode} before it answered")
        try:
            with urllib.request.urlopen(address):
                return
        except OSError:
            time.sleep(0.1)
    raise SystemExit(f"sift did not answer at {address} within 30 seconds")
