"""The instructions for AI agents name files and symbols that exist, and hold no personal data."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
PACKAGE = ROOT / "custom_components/vtherm_floorpredict"
FILES = [ROOT / "AGENTS.md", ROOT / "CLAUDE.md", *sorted((ROOT / ".agents/context").glob("*.md")),
         *sorted((ROOT / ".claude/agents").glob("*.md"))]
LOCAL = {".agents/local/", ".claude/settings.local.json", "CLAUDE.local.md"}   # ignored by git
REFERENCE = re.compile(r"`([\w./-]+(?:\.(?:py|md|json|sh)|/))(?:::(\w+))?`")
PERSONAL = {
    "e-mail": re.compile(r"[\w.+-]+@[\w-]+\.\w+"),
    "address": re.compile(r"https?://|\b\d{1,3}(?:\.\d{1,3}){3}\b"),
    "token": re.compile(r"\b[0-9a-f]{32,}\b|\beyJ[\w-]{10,}"),
    "entity": re.compile(r"\b(?:sensor|climate|switch|binary_sensor|input_boolean)\.[a-z0-9_]+\b"),
    "home folder": re.compile(r"/home/\w+|/Users/\w+"),
}


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_files_and_symbols_exist(path):
    for name, symbol in REFERENCE.findall(path.read_text(encoding="utf-8")):
        if name in LOCAL:
            continue
        found = [base / name for base in (ROOT, PACKAGE, PACKAGE / "floorpredict") if (base / name).exists()]
        assert found, f"{path.name}: {name} does not exist"
        if symbol:
            assert re.search(rf"\b{symbol}\b", found[0].read_text(encoding="utf-8")), f"{path.name}: {name}::{symbol}"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_no_personal_data(path):
    for kind, pattern in PERSONAL.items():
        assert not (found := pattern.search(path.read_text(encoding="utf-8"))), f"{path.name}: {kind} {found}"
