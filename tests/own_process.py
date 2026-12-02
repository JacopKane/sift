"""A sift in a process of its own, on a real port, so that it can be killed.

    python -m tests.own_process <home> <quarantine>

It prints its port. The app is the one everybody runs, with one route more, for the
verdicts that are given by hand.
"""

from __future__ import annotations

import socket
import sys
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Request

from sift.api import create_app
from tests.by_hand import judge_by_hand


def main(home: str, quarantine: str) -> None:
    app = create_app(home=Path(home), quarantine=Path(quarantine))

    @app.post("/judged-by-hand")
    async def judged_by_hand(request: Request) -> dict[str, Any]:
        asked = await request.json()
        return judge_by_hand(app.state.surveys, asked["root"], asked["judged"])

    # The page's own route for files would answer before one that was added later.
    app.router.routes.insert(0, app.router.routes.pop())

    with socket.socket() as ours:
        ours.bind(("127.0.0.1", 0))
        # Listening before the port is told, so nobody can come too early.
        ours.listen()
        print(ours.getsockname()[1], flush=True)
        uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[ours])


if __name__ == "__main__":
    main(*sys.argv[1:])
