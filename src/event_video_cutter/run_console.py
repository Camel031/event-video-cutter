"""Launch the operator console web server."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn

from event_video_cutter.api import create_app

app = create_app()


def main() -> None:
    # Port is configurable: on machines with Hyper-V/WSL/Docker, the OS may
    # reserve a dynamic range that swallows 8765 (bind fails with WinError 10013).
    port = int(os.environ.get("CONSOLE_PORT", "8765"))
    uvicorn.run(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
