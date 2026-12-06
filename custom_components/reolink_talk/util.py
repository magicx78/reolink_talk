"""Small dependency-free helpers for reolink_talk."""

from __future__ import annotations

import os
from collections.abc import Mapping

LOCAL_MEDIA_SOURCE_PREFIX = "media-source://media_source/"


def parse_local_media_source_id(media_id: str) -> tuple[str, str] | None:
    """Parse a Home Assistant local-media URI into directory ID and path.

    Home Assistant encodes local media as
    ``media-source://media_source/<directory-id>/<relative-path>``.  The
    first ``local`` in the standard ``.../local/file.mp3`` form is therefore
    the directory ID, not part of the path.
    """
    if not media_id.startswith(LOCAL_MEDIA_SOURCE_PREFIX):
        return None

    identifier = media_id.removeprefix(LOCAL_MEDIA_SOURCE_PREFIX)
    directory_id, separator, relative_path = identifier.partition("/")
    if not directory_id or not separator or not relative_path:
        # The ID is not echoed: error messages end up in the log.
        raise ValueError("Invalid local media-source ID")

    return directory_id, relative_path


# Reading used before PR 8: media-source://media_source/local/<dir_id>/<path>,
# and .../local/<file> meant dir_id "media" (hard fallback /config/media).
LEGACY_LOCAL_MEDIA_PREFIX = LOCAL_MEDIA_SOURCE_PREFIX + "local/"
LEGACY_DEFAULT_DIR_ID = "media"
LEGACY_MEDIA_DIR_FALLBACK = "/config/media"


def _parse_legacy_local_media_id(media_id: str) -> tuple[str, str] | None:
    """Return (dir_id, path) under the pre-PR-8 reading, or None."""
    if not media_id.startswith(LEGACY_LOCAL_MEDIA_PREFIX):
        return None
    rest = media_id.removeprefix(LEGACY_LOCAL_MEDIA_PREFIX).lstrip("/")
    directory_id, separator, relative_path = rest.partition("/")
    if not separator:
        return LEGACY_DEFAULT_DIR_ID, directory_id
    return directory_id, relative_path


def _path_inside(base_dir: str, relative_path: str) -> str:
    """Join base_dir and relative_path; refuse anything that leaves base_dir.

    The check is on the path text (abspath normalises `..` and absolute
    parts), so `..` and absolute paths cannot leave base_dir. Symlinks the
    user placed inside the media folder (e.g. /media/nas -> /mnt/nas) are
    followed, as in Home Assistant's own media source.
    """
    base = os.path.abspath(str(base_dir))
    path = os.path.abspath(os.path.join(base, relative_path))
    if path != base and not path.startswith(base + os.sep):
        raise ValueError("Invalid media path")
    return path


def local_media_candidates(media_id: str, media_dirs: Mapping[str, str]) -> list[str] | None:
    """Return the file paths a local media-source ID may mean, best first.

    None if media_id is not a local media-source ID. The current reading
    (``.../<dir_id>/<path>``) comes first, the pre-PR-8 reading second so old
    automations keep working. A reading that would leave its media directory
    is skipped, so the other one can still be used; no returned path lies
    outside its directory. Raises ValueError("Invalid media path") if every
    reading with a known directory leaves it, and ValueError("Unknown local
    media directory") if no reading names a known directory.
    """
    current = parse_local_media_source_id(media_id)
    if current is None:
        return None

    candidates: list[str] = []
    escaped = False
    readings = ((current, False), (_parse_legacy_local_media_id(media_id), True))
    for reading, legacy in readings:
        if reading is None:
            continue
        directory_id, relative_path = reading
        base_dir = media_dirs.get(directory_id)
        if base_dir is None and legacy and directory_id == LEGACY_DEFAULT_DIR_ID:
            base_dir = LEGACY_MEDIA_DIR_FALLBACK
        if base_dir is None:
            continue
        try:
            path = _path_inside(base_dir, relative_path)
        except ValueError:
            escaped = True
            continue
        if path not in candidates:
            candidates.append(path)

    if not candidates:
        raise ValueError("Invalid media path" if escaped else "Unknown local media directory")
    return candidates


def read_first_file(paths: list[str]) -> bytes:
    """Return the content of the first path that is a file (blocking I/O)."""
    for path in paths:
        if os.path.isfile(path):
            with open(path, "rb") as file:
                return file.read()
    raise FileNotFoundError("Local media file not found")


def ensure_bytes(value: bytes | bytearray | memoryview | str, *, name: str = "value") -> bytes:
    """Return value as bytes.

    bytes are returned unchanged, bytearray/memoryview are copied to bytes and
    str is UTF-8 encoded. Anything else (including None) raises a TypeError
    with a clear message instead of the opaque Cryptodome error
    "Object type <class 'str'> cannot be passed to C code".
    """
    if isinstance(value, bytes):
        return value
    if isinstance(value, (bytearray, memoryview)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    raise TypeError(f"{name} must be bytes, bytearray, or str; got {type(value).__name__}")
