"""The texts shown by the Home Assistant frontend are ICU messages: '<' starts a tag and '{' a
placeholder. A literal '<thermostat>' in the model file label showed "Translation error:
UNCLOSED_TAG" in the FloorPredict settings."""
import json
import os
import re

import pytest

DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "custom_components", "vtherm_floorpredict", "translations")


def strings(node, path=""):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from strings(v, f"{path}/{k}")
    elif isinstance(node, str):
        yield path, node


@pytest.mark.parametrize("lang", sorted(f[:-5] for f in os.listdir(DIR) if f.endswith(".json")))
def test_no_tag_and_only_simple_placeholders(lang):
    data = json.load(open(os.path.join(DIR, f"{lang}.json"), encoding="utf-8"))
    for path, text in strings(data):
        assert "<" not in text and ">" not in text, (path, text)
        assert re.sub(r"\{[A-Za-z_][A-Za-z0-9_]*\}", "", text).count("{") == 0, (path, text)
        assert re.sub(r"\{[A-Za-z_][A-Za-z0-9_]*\}", "", text).count("}") == 0, (path, text)


def test_same_keys_in_every_language():
    keys = {}
    for f in sorted(os.listdir(DIR)):
        if f.endswith(".json"):
            keys[f] = {p for p, _t in strings(json.load(open(os.path.join(DIR, f), encoding="utf-8")))}
    assert len({frozenset(v) for v in keys.values()}) == 1, {k: len(v) for k, v in keys.items()}
