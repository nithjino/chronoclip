"""Atomic writes for filesystem-backed application state."""

from contextlib import suppress
from os import fsync
from pathlib import Path
from tempfile import NamedTemporaryFile


def write_atomically(path: Path, content: bytes, *, sync: bool = False) -> None:
    """Replace a file with a complete write from a private sibling temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            file.write(content)
            if sync:
                file.flush()
                fsync(file.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            with suppress(FileNotFoundError):
                temporary.unlink()
