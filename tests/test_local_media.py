"""Local media-source paths: PR 8's reading first, the old reading as fallback.

PR 8 reads media-source://media_source/<dir_id>/<path>. Before it, this
integration read media-source://media_source/local/<dir_id>/<path> (and
.../local/<file> as dir_id "media", mapped to /config/media when HA has no
"media" dir). Automations written for the old reading must keep working, and
`..` and absolute paths can never take a candidate outside its media
directory; symlinks placed inside a media folder are followed, as in Home
Assistant's own media source. A reading that would leave its folder is
skipped, not fatal: the other reading can still be valid.
"""

from __future__ import annotations

import os

import pytest

from custom_components.reolink_talk import util
from custom_components.reolink_talk.util import local_media_candidates, read_first_file

PREFIX = "media-source://media_source/"


@pytest.fixture
def dirs(tmp_path):
    """Two media dirs side by side plus a secret file next to (outside) them."""
    local = tmp_path / "local_dir"
    media = tmp_path / "media_dir"
    local.mkdir()
    media.mkdir()
    (tmp_path / "secret.mp3").write_bytes(b"SECRET")
    return local, media


def _find(media_id, media_dirs):
    return read_first_file(local_media_candidates(media_id, media_dirs))


def test_not_a_local_media_id_returns_none():
    assert local_media_candidates("https://example.invalid/chime.mp3", {}) is None
    assert local_media_candidates("media-source://tts/cloud?message=hi", {}) is None


def test_new_form_reads_first_element_as_dir_id(dirs):
    local, _ = dirs
    (local / "door.mp3").write_bytes(b"NEW")
    assert _find(PREFIX + "local/door.mp3", {"local": str(local)}) == b"NEW"


def test_new_form_with_other_dir_id_and_subfolder(dirs):
    _, media = dirs
    (media / "chimes").mkdir()
    (media / "chimes" / "front.mp3").write_bytes(b"NAS")
    assert _find(PREFIX + "nas/chimes/front.mp3", {"nas": str(media)}) == b"NAS"


def test_old_form_local_local_falls_back(dirs):
    """Old README form .../local/local/x.mp3 = dir "local", file x.mp3."""
    local, _ = dirs
    (local / "door.mp3").write_bytes(b"OLD")
    assert _find(PREFIX + "local/local/door.mp3", {"local": str(local)}) == b"OLD"


def test_old_form_local_media_uses_configured_media_dir(dirs):
    local, media = dirs
    (media / "door.mp3").write_bytes(b"MEDIA")
    assert _find(PREFIX + "local/media/door.mp3", {"local": str(local), "media": str(media)}) == b"MEDIA"


def test_old_form_media_falls_back_to_config_media(dirs, monkeypatch):
    """Without a "media" dir in HA, the old reading used /config/media."""
    local, media = dirs
    monkeypatch.setattr(util, "LEGACY_MEDIA_DIR_FALLBACK", str(media))
    (media / "door.mp3").write_bytes(b"CONFIG_MEDIA")
    assert _find(PREFIX + "local/media/door.mp3", {"local": str(local)}) == b"CONFIG_MEDIA"


def test_old_form_bare_file_meant_media_dir(dirs, monkeypatch):
    """Old reading of .../local/<file> was dir "media"; used if not in "local"."""
    local, media = dirs
    monkeypatch.setattr(util, "LEGACY_MEDIA_DIR_FALLBACK", str(media))
    (media / "door.mp3").write_bytes(b"CONFIG_MEDIA")
    assert _find(PREFIX + "local/door.mp3", {"local": str(local)}) == b"CONFIG_MEDIA"


def test_new_form_wins_when_both_files_exist(dirs):
    local, _ = dirs
    (local / "local").mkdir()
    (local / "local" / "door.mp3").write_bytes(b"SUBFOLDER")
    (local / "door.mp3").write_bytes(b"TOP")
    assert _find(PREFIX + "local/local/door.mp3", {"local": str(local)}) == b"SUBFOLDER"


def test_missing_file_under_both_readings(dirs):
    local, _ = dirs
    with pytest.raises(FileNotFoundError):
        _find(PREFIX + "local/local/nope.mp3", {"local": str(local)})


def test_unknown_dir_id_under_both_readings():
    with pytest.raises(ValueError, match="Unknown local media directory"):
        local_media_candidates(PREFIX + "nas/door.mp3", {"local": "/media"})


@pytest.mark.parametrize(
    "rest",
    (
        "local/../secret.mp3",  # new reading escapes "local", old names no known dir
        "local/local/../../secret.mp3",  # new and old reading escape "local"
        "local//etc/passwd",  # absolute path in the new reading, old names no known dir
        "local/media/../../secret.mp3",  # both escape
        "media/../secret.mp3",  # new reading, other dir id
    ),
)
def test_path_traversal_is_refused_for_both_readings(dirs, rest):
    local, media = dirs
    media_dirs = {"local": str(local), "media": str(media)}
    with pytest.raises(ValueError, match="Invalid media path"):
        local_media_candidates(PREFIX + rest, media_dirs)


def test_path_traversal_refused_via_config_media_fallback(dirs, monkeypatch):
    local, media = dirs
    monkeypatch.setattr(util, "LEGACY_MEDIA_DIR_FALLBACK", str(media))
    with pytest.raises(ValueError, match="Invalid media path"):
        local_media_candidates(PREFIX + "local/media/../../secret.mp3", {"local": str(local)})


def _inside(paths, *folders):
    """Lexical check (symlinks are not resolved, as in the code under test)."""
    roots = [os.path.abspath(folder) + os.sep for folder in folders]
    return all(any(os.path.abspath(path).startswith(root) for root in roots) for path in paths)


def test_escaping_reading_is_skipped_when_other_reading_is_inside(dirs):
    """New reading local/door.mp3 is fine even though the old one escapes "media"."""
    local, media = dirs
    (local / "door.mp3").write_bytes(b"NEW")
    media_dirs = {"local": str(local), "media": str(media)}
    candidates = local_media_candidates(PREFIX + "local/media/../door.mp3", media_dirs)
    assert _inside(candidates, local, media)
    assert read_first_file(candidates) == b"NEW"


def test_old_form_double_slash_bare_file(dirs, monkeypatch):
    """Old code stripped the slash: .../local//door.mp3 meant /config/media/door.mp3."""
    local, media = dirs
    monkeypatch.setattr(util, "LEGACY_MEDIA_DIR_FALLBACK", str(media))
    (media / "door.mp3").write_bytes(b"CONFIG_MEDIA")
    candidates = local_media_candidates(PREFIX + "local//door.mp3", {"local": str(local)})
    assert _inside(candidates, media)
    assert read_first_file(candidates) == b"CONFIG_MEDIA"


def test_double_slash_after_dir_uses_inside_reading(dirs):
    """.../local/local//door.mp3: the old reading is absolute (skipped), the new one is inside."""
    local, _ = dirs
    (local / "local").mkdir()
    (local / "local" / "door.mp3").write_bytes(b"SUB")
    candidates = local_media_candidates(PREFIX + "local/local//door.mp3", {"local": str(local)})
    assert _inside(candidates, local)
    assert read_first_file(candidates) == b"SUB"


def test_symlink_placed_inside_media_dir_is_followed(dirs, tmp_path):
    """Like Home Assistant's own media source: a symlink the user put inside
    the media folder (e.g. /media/nas -> /mnt/nas) is followed."""
    local, _ = dirs
    nas = tmp_path / "nas"
    (nas / "chimes").mkdir(parents=True)
    (nas / "chimes" / "front.mp3").write_bytes(b"NAS")
    (local / "nas").symlink_to(nas, target_is_directory=True)
    (local / "door.mp3").symlink_to(nas / "chimes" / "front.mp3")
    media_dirs = {"local": str(local)}

    assert _find(PREFIX + "local/nas/chimes/front.mp3", media_dirs) == b"NAS"
    assert _find(PREFIX + "local/door.mp3", media_dirs) == b"NAS"
    assert _find(PREFIX + "local/local/nas/chimes/front.mp3", media_dirs) == b"NAS"  # old reading


def test_dotdot_next_to_a_symlink_is_still_refused(dirs, tmp_path):
    """`..` is resolved on the path text, so it cannot climb out via a symlink."""
    local, _ = dirs
    (local / "nas").symlink_to(tmp_path / "nas_target", target_is_directory=True)
    with pytest.raises(ValueError, match="Invalid media path"):
        local_media_candidates(PREFIX + "local/nas/../../secret.mp3", {"local": str(local)})


def test_symlink_inside_media_dir_to_inside_is_fine(dirs):
    local, _ = dirs
    (local / "real.mp3").write_bytes(b"REAL")
    (local / "alias.mp3").symlink_to(local / "real.mp3")
    assert _find(PREFIX + "local/alias.mp3", {"local": str(local)}) == b"REAL"


def test_media_dir_that_is_itself_a_symlink_works(dirs, tmp_path):
    """e.g. /media -> /mnt/data/media on some installs."""
    local, _ = dirs
    (local / "door.mp3").write_bytes(b"LINKED")
    link = tmp_path / "media_link"
    link.symlink_to(local, target_is_directory=True)
    assert _find(PREFIX + "local/door.mp3", {"local": str(link)}) == b"LINKED"
    with pytest.raises(ValueError, match="Invalid media path"):
        local_media_candidates(PREFIX + "local/../secret.mp3", {"local": str(link)})


def test_error_messages_do_not_echo_the_media_id(dirs):
    local, _ = dirs
    media_id = PREFIX + "local/../secret-token-123.mp3"
    with pytest.raises(ValueError) as err:
        local_media_candidates(media_id, {"local": str(local)})
    assert "secret-token-123" not in str(err.value)
