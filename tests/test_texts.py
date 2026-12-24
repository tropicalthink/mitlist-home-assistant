"""Every text is there, in every language."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest
import yaml

from custom_components.mitlist.news import KINDS
from custom_components.mitlist.services import ENTITY_ACTIONS, HOUSEHOLD_ACTIONS

HERE = Path(__file__).parent.parent / "custom_components" / "mitlist"
CODE = "\n".join(path.read_text() for path in HERE.glob("*.py"))


def flat(tree: dict[str, Any], before: str = "") -> dict[str, str]:
    """Return the texts by their paths."""
    found: dict[str, str] = {}
    for key, value in tree.items():
        path = f"{before}.{key}" if before else key
        found |= flat(value, path) if isinstance(value, dict) else {path: value}
    return found


def texts(language: str) -> dict[str, str]:
    """Return a language's texts."""
    return flat(json.loads((HERE / "translations" / f"{language}.json").read_text()))


ENGLISH = texts("en")
ICONS = json.loads((HERE / "icons.json").read_text())


@pytest.mark.parametrize("language", ["de", "es", "fr", "nl"])
def test_every_language_says_the_same(language: str) -> None:
    """No text is missing, and each keeps its placeholders."""
    found = texts(language)
    assert found.keys() == ENGLISH.keys()
    for path, text in found.items():
        assert text.strip()
        assert set(re.findall(r"{\w+}", text)) == set(re.findall(r"{\w+}", ENGLISH[path])), path


def test_what_the_code_says() -> None:
    """Every key the code uses is a text."""
    keys = set(re.findall(r'(?:translation_key=|_invalid\(\s*)"(\w+)"', CODE))
    keys |= {"which_household", "not_loaded"}
    # Entities, issues and sensors have their keys elsewhere.
    known = {path.split(".")[-2] for path in ENGLISH if path.startswith(("exceptions", "entity"))}
    known |= {path.split(".")[1] for path in ENGLISH if path.startswith("issues")}
    assert keys <= known
    said = {path.split(".")[1] for path in ENGLISH if path.startswith("exceptions")}
    assert {key for key in said if f'"{key}"' not in CODE} == set()


def test_events() -> None:
    """Every type of event has its words."""
    for subject, kind in KINDS.values():
        assert f"entity.event.{subject}.state_attributes.event_type.state.{kind}" in ENGLISH


def test_entities_have_icons() -> None:
    """Except where the device class brings one."""
    named = {tuple(path.split(".")[1:3]) for path in ENGLISH if path.startswith("entity.")}
    drawn = {(domain, key) for domain, keys in ICONS["entity"].items() for key in keys}
    assert named - drawn == {("binary_sensor", "live_updates")}
    # A list is called what it is called in mitlist.
    assert drawn - named == {("todo", "list")}


def test_actions() -> None:
    """The picker, the texts, the icons and the code know the same actions and fields."""
    described = yaml.safe_load((HERE / "services.yaml").read_text())
    schemas = {name: {"household", *map(str, s[0])} for name, s in HOUSEHOLD_ACTIONS.items()}
    schemas |= {name: set(map(str, schema)) for name, _, _, schema in ENTITY_ACTIONS}
    assert described.keys() == schemas.keys() == ICONS["services"].keys()
    for name, about in described.items():
        assert set(about["fields"]) == schemas[name], name
        for field, more in about["fields"].items():
            for word in ("name", "description"):
                assert f"services.{name}.fields.{field}.{word}" in ENGLISH
            if options := more["selector"].get("select"):
                for option in options["options"]:
                    key = f"selector.{options['translation_key']}.options.{option}"
                    assert key in ENGLISH
    fields = {tuple(path.split(".")[1:4:2]) for path in ENGLISH if ".fields." in path}
    assert fields == {
        (name, field) for name, about in described.items() for field in about["fields"]
    }
