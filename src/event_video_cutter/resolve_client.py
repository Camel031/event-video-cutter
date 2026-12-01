"""Thin wrapper that connects to a running DaVinci Resolve instance."""
from dataclasses import dataclass
from typing import Any

from event_video_cutter.config import inject_resolve_modules_path


@dataclass
class ResolveHandles:
    resolve: Any
    project_manager: Any
    project: Any
    media_pool: Any


def connect() -> ResolveHandles:
    """Connect to Resolve and return the core scripting objects.

    Raises RuntimeError if Resolve is not running or has no open project.
    """
    inject_resolve_modules_path()
    import DaVinciResolveScript as dvr

    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        raise RuntimeError("Cannot reach Resolve. Is the application running?")
    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject()
    if project is None:
        raise RuntimeError("No project open in Resolve.")
    media_pool = project.GetMediaPool()
    return ResolveHandles(resolve, pm, project, media_pool)
