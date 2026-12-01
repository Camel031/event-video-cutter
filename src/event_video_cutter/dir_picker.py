"""Directory listing for the console's in-browser folder picker.

A browser page can't open a native picker that returns an absolute path, and a
server-spawned native dialog is unreliable here (it renders on the server's window
station and is often invisible). So the backend just lists directories and the
console renders a navigable folder browser inside the page.
"""
import os
import string


def list_dir(path: str = "") -> dict:
    """List the sub-directories of `path` for the folder browser.

    Empty path -> list available drive roots. Returns
    {path, parent, dirs, drives}: `parent` is "" at a drive root and None while
    listing drives. On a permission/IO error, returns empty dirs plus an `error`.
    """
    if not path:
        drives = [f"{c}:\\" for c in string.ascii_uppercase if os.path.exists(f"{c}:\\")]
        return {"path": "", "parent": None, "dirs": [], "drives": drives}

    path = os.path.abspath(path)
    dirs = []
    try:
        for name in os.listdir(path):
            try:
                if os.path.isdir(os.path.join(path, name)):
                    dirs.append(name)
            except OSError:
                continue
    except OSError as e:
        parent = os.path.dirname(path)
        return {
            "path": path, "parent": "" if parent == path else parent,
            "dirs": [], "drives": [], "error": str(e),
        }

    dirs.sort(key=str.lower)
    parent = os.path.dirname(path)
    return {
        "path": path,
        "parent": "" if parent == path else parent,  # "" at a drive root -> drive list
        "dirs": dirs,
        "drives": [],
    }
