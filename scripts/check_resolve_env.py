"""Spike: verify this Python can connect to a running DaVinci Resolve."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from event_video_cutter.config import inject_resolve_modules_path


def main() -> int:
    inject_resolve_modules_path()
    try:
        import DaVinciResolveScript as dvr
    except ImportError as exc:
        print(f"FAIL import DaVinciResolveScript: {exc}")
        return 1
    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        print("FAIL scriptapp('Resolve') returned None (is Resolve running?)")
        return 2
    print(f"OK product={resolve.GetProductName()} version={resolve.GetVersionString()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
