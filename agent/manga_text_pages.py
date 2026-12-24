"""Page order inside a chapter file. Alone in a file because manga_text_worker.py runs in another Python folder."""
import re


def pages_of(names: list[str]) -> list[str]:
    """The same page order as the reader (used by manga_text.py and its worker)."""
    key = lambda s: [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", s)]  # noqa: E731
    return sorted((n for n in names if n.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif")) and not n.startswith("__MACOSX")), key=key)
