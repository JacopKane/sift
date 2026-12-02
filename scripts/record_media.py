"""Records pictures of sift from a pretend Mac, for the README.

    .venv/bin/python -m scripts.record_media --home /Users/Shared/demo --out /tmp/media plan

Builds the demo home when there is none yet, and leaves it there for the next
shot. Only the page is recorded, in an empty browser profile, never the screen.
"""

from __future__ import annotations

import argparse
import base64
import html
import os
import pwd
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple

from playwright.sync_api import Page, sync_playwright

from tests.machine import DEMO_MARK, build_demo

RECORDING_SCALE = 250
"""Makes the largest demo file 1.2 GB, which is also about what the home costs on disk."""

WIDTH, HEIGHT = 1200, 760


class Frame(NamedTuple):
    at: float
    png: bytes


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


def private_words(text: str, home: Path) -> list[str]:
    """The real user's names in *text*, and any /Users/ path that is not the demo home."""
    user = pwd.getpwuid(os.getuid())
    names = {user.pw_name, *re.findall(r"\w{3,}", user.pw_gecos)}
    elsewhere = re.sub(rf"{re.escape(str(home))}(?=[/\s\"'<]|$)", "~", text)
    return [
        *sorted(name for name in names if name.casefold() in text.casefold()),
        *re.findall(r"/Users/[^\s\"'<>]*", elsewhere),
    ]


def stop_on_private_words(page: Page, home: Path) -> None:
    # The whole document rather than the visible text, as tooltips get recorded too.
    found = private_words(html.unescape(page.content()), home)
    if found:
        raise SystemExit(f"Stopped: the page shows {', '.join(found)}")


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


# -------------------------------------------------------------------- shots ----


def click(page: Page, button: str) -> None:
    print(f"click {button}")
    page.get_by_role("button", name=re.compile(f"^{re.escape(button)}")).click()


def survey_downloads(page: Page) -> None:
    click(page, "Downloads")
    page.get_by_role("heading", name="Breakdown").wait_for()
    page.get_by_label("Scanning").wait_for(state="detached", timeout=120_000)


def first_screen(page: Page) -> bytes:
    return page.screenshot()


def plan(page: Page) -> bytes:
    survey_downloads(page)
    return page.screenshot()


def basket(page: Page) -> bytes:
    survey_downloads(page)
    click(page, "Add node_modules to the Trash")
    click(page, "Empty")
    page.get_by_role("status").filter(has_text=re.compile("^moved ")).wait_for()
    return page.screenshot()


def scan(page: Page) -> bytes:
    """The whole scan, as the browser drew it, from before the click to after the plan."""
    frames: list[Frame] = []
    devtools = page.context.new_cdp_session(page)

    def keep(event: dict[str, Any]) -> None:
        frames.append(Frame(event["metadata"]["timestamp"], base64.b64decode(event["data"])))
        devtools.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})

    devtools.on("Page.screencastFrame", keep)
    devtools.send("Page.startScreencast", {"format": "png", "maxWidth": WIDTH, "maxHeight": HEIGHT})
    # Held on purpose, so the GIF opens on the question and ends on the answer.
    page.wait_for_timeout(800)
    started = time.monotonic()
    survey_downloads(page)
    print(f"the scan took {time.monotonic() - started:.1f} seconds")
    page.wait_for_timeout(1500)
    devtools.send("Page.stopScreencast")
    return _as_gif(frames)


SHOTS: dict[str, tuple[str, Callable[[Page], bytes]]] = {
    "first-screen": ("png", first_screen),
    "scan": ("gif", scan),
    "plan": ("png", plan),
    "basket": ("png", basket),
}


def _as_gif(frames: list[Frame]) -> bytes:
    """Each frame stays as long as it did on screen, so the GIF runs in real time."""
    ends = [frame.at for frame in frames[1:]] + [frames[-1].at + 1.5]
    with tempfile.TemporaryDirectory(prefix="sift-frames-") as folder:
        work = Path(folder)
        lines = []
        for number, (frame, end) in enumerate(zip(frames, ends, strict=True)):
            (work / f"{number:05}.png").write_bytes(frame.png)
            lines.append(f"file '{number:05}.png'\nduration {max(end - frame.at, 0.01):.4f}\n")
        # ffmpeg ignores the last duration unless the frame is named once more.
        (work / "list.txt").write_text("".join(lines) + f"file '{len(frames) - 1:05}.png'\n")

        palette = "split[a][b];[a]palettegen=stats_mode=full[p];[b][p]paletteuse=dither=none"
        filters = f"fps=12,scale=1000:-1:flags=lanczos,{palette}"
        concat = ["-f", "concat", "-i", str(work / "list.txt")]
        subprocess.run(
            ["ffmpeg", "-v", "error", *concat, "-vf", filters, work / "raw.gif"], check=True
        )
        subprocess.run(
            ["gifsicle", "-O3", "--lossy=30", work / "raw.gif", "-o", work / "small.gif"],
            check=True,
        )
        return (work / "small.gif").read_bytes()


def record(home: Path, shot: str, theme: str) -> bytes:
    take = SHOTS[shot][1]
    with sift_on(home) as address, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(
            viewport={"width": WIDTH, "height": HEIGHT},
            device_scale_factor=2,
            color_scheme="dark" if theme == "dark" else "light",
        )
        page.goto(address)
        page.get_by_role("button", name=re.compile("^Downloads")).wait_for()
        stop_on_private_words(page, home)
        taken = take(page)
        # Again on what the shot ended on, before anything is written to disk.
        stop_on_private_words(page, home)
        browser.close()
    return taken


def main() -> None:
    parser = argparse.ArgumentParser(description="Record a picture of sift from a pretend Mac.")
    parser.add_argument("--home", type=Path, required=True, help="the demo home, built if missing")
    parser.add_argument("--out", type=Path, required=True, help="folder the picture goes to")
    parser.add_argument("--theme", choices=["light", "dark"], default="light")
    parser.add_argument("shot", choices=list(SHOTS))
    options = parser.parse_args()

    # Links resolved once, here, so every later comparison is between real places.
    home = options.home.resolve()
    if not home.exists():
        build_demo(home, RECORDING_SCALE)

    taken = record(home, options.shot, options.theme)

    suffix = "-dark" if options.theme == "dark" else ""
    picture = options.out / f"{options.shot}{suffix}.{SHOTS[options.shot][0]}"
    options.out.mkdir(parents=True, exist_ok=True)
    picture.write_bytes(taken)
    print(f"saved {picture}")


if __name__ == "__main__":
    main()
