"""Filename sanitisation and collision-avoidance for output segments."""

ILLEGAL = set('\\/:*?"<>|')


def sanitize_filename(name: str) -> str:
    """Remove characters illegal on Windows filesystems and trim whitespace."""
    cleaned = "".join(ch for ch in name if ch not in ILLEGAL)
    return cleaned.strip()


def dedupe_name(name: str, existing: set[str]) -> str:
    """Return name, or name_2, name_3... if it collides with existing names."""
    if name not in existing:
        return name
    n = 2
    while f"{name}_{n}" in existing:
        n += 1
    return f"{name}_{n}"
