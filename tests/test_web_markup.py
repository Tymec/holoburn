"""The page markup must be balanced.

One stray closing tag ends a panel early, and the rest of that panel then
shows on every screen. Browsers never report it, so check it here.
"""

from html.parser import HTMLParser
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
VOID = set("area base br col embed hr img input link meta source track wbr".split())


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__()
        self.open, self.errors, self.outside = [], [], []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if "isec" in classes and not any("panel" in c for _, _, c in self.open):
            self.outside.append(attrs.get("id") or self.getpos()[0])
        if tag not in VOID:
            self.open.append((tag, self.getpos()[0], classes))

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if self.open and self.open[-1][0] == tag:
            self.open.pop()
        else:
            self.errors.append(f"line {self.getpos()[0]}: stray </{tag}>")


@pytest.mark.parametrize("name", ["index.html", "login.html"])
def test_tags_are_balanced(name):
    tree = _Tree()
    tree.feed((STATIC / name).read_text(encoding="utf-8"))
    assert tree.errors == []
    assert tree.open == []
    assert tree.outside == [], "form sections outside their panel"
