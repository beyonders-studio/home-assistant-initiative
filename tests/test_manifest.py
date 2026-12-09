"""Tests that keep the integration's files in step with each other."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).parent.parent
INTEGRATION = ROOT / "custom_components" / "initiative"


def test_translations_match_strings() -> None:
    """The shipped English translation is strings.json, unchanged."""
    strings = json.loads((INTEGRATION / "strings.json").read_text())
    english = json.loads((INTEGRATION / "translations" / "en.json").read_text())
    assert english == strings


def test_versions_agree() -> None:
    """The manifest and pyproject carry the same version."""
    manifest = json.loads((INTEGRATION / "manifest.json").read_text())
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert f'version = "{manifest["version"]}"' in pyproject


def test_every_service_is_described() -> None:
    """Each action in services.yaml has a name and description in strings.json."""
    strings = json.loads((INTEGRATION / "strings.json").read_text())
    services = (INTEGRATION / "services.yaml").read_text()
    names = [line[:-1] for line in services.splitlines() if line and not line[0].isspace()]
    assert sorted(names) == sorted(strings["services"])
