"""strings.json and the translations must name the same keys."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

COMPONENT = Path(__file__).parent.parent / "custom_components" / "reolink_talk"


def _keys(node, prefix=""):
    if isinstance(node, dict):
        return {key for name, child in node.items() for key in _keys(child, f"{prefix}{name}.")}
    return {prefix.rstrip(".")}


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("language", ["en", "de"])
def test_translation_has_the_same_keys_as_strings(language):
    assert _keys(_load(COMPONENT / "translations" / f"{language}.json")) == _keys(_load(COMPONENT / "strings.json"))


def test_english_translation_matches_strings():
    assert _load(COMPONENT / "translations" / "en.json") == _load(COMPONENT / "strings.json")


def test_general_volume_option_is_described_with_a_siren_warning():
    for language, word in (("en", "siren"), ("de", "Sirene")):
        options = _load(COMPONENT / "translations" / f"{language}.json")["options"]["step"]["init"]
        assert "use_general_volume" in options["data"]
        assert word in options["data_description"]["use_general_volume"]
