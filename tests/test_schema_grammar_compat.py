"""Every JSON-schema `pattern` this server publishes must be readable by grammar-based decoders.

llama.cpp turns a tool's JSON schema into a GBNF grammar, and its regex translator does not accept the shorthand classes \\w \\d \\s (or
their negations) INSIDE a character class: `[\\w./+-]` fails with "failed to parse grammar" before generation starts, so a local model can
not use ANY tool of a server whose schema carries one. Spell the class out: `[A-Za-z0-9_./+-]`.
Runnable with pytest or standalone (`python tests/test_schema_grammar_compat.py`).
"""
from __future__ import annotations

import importlib
import os
import pkgutil
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pydantic import BaseModel  # noqa: E402

import proxmox_mcp.tools as tools_pkg  # noqa: E402
from proxmox_mcp.tools.guest_create import _VOLID  # noqa: E402

SHORTHAND = set("wWdDsSfv")   # shorthand classes, plus \\f \\v: llama.cpp's grammar parser knows only \\x \\u \\U \\t \\r \\n \\\\ \\" \\[ \\]


def shorthand_in_class(pattern: str) -> list[str]:
    """Return the character classes of `pattern` that contain \\w \\d \\s style shorthands (empty list = fine)."""
    bad, i, n = [], 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "\\":
            i += 2
            continue
        if c == "[":
            j, esc = i + 1, False
            if j < n and pattern[j] == "^":
                j += 1
            if j < n and pattern[j] == "]":      # a literal ] right after the opening bracket
                j += 1
            start = i
            while j < n and pattern[j] != "]":
                if pattern[j] == "\\":
                    if j + 1 < n and pattern[j + 1] in SHORTHAND:
                        esc = True
                    j += 2
                    continue
                j += 1
            if esc:
                bad.append(pattern[start:j + 1])
            i = j + 1
            continue
        i += 1
    return bad


def _patterns(node, path=""):
    if isinstance(node, dict):
        if isinstance(node.get("pattern"), str):
            yield path, node["pattern"]
        for k, v in node.items():
            yield from _patterns(v, f"{path}/{k}")
    elif isinstance(node, list):
        for k, v in enumerate(node):
            yield from _patterns(v, f"{path}[{k}]")


def _all_models():
    mods = [importlib.import_module("proxmox_mcp.models")]
    for m in pkgutil.iter_modules(tools_pkg.__path__):
        mods.append(importlib.import_module(f"proxmox_mcp.tools.{m.name}"))
    seen = set()
    for mod in mods:
        for obj in vars(mod).values():
            if isinstance(obj, type) and issubclass(obj, BaseModel) and obj is not BaseModel and obj not in seen:
                seen.add(obj)
                yield obj


def test_detector_finds_the_known_bad_shapes_and_ignores_good_ones():
    assert shorthand_in_class(r"^[A-Za-z0-9][\w./+-]*$") == [r"[\w./+-]"]
    assert shorthand_in_class(r"[^\s]+") == [r"[^\s]"]
    assert shorthand_in_class(r"a[\d-]b[x]") == [r"[\d-]"]
    assert shorthand_in_class(r"^[A-Za-z0-9_./+-]*$") == []
    assert shorthand_in_class(r"[^\x00\f\v ]") == [r"[^\x00\f\v ]"]
    assert shorthand_in_class(r"[^\x00\t\n\r\x0b\x0c ]") == []
    assert shorthand_in_class(r"\w+\.\d{2}") == []                 # shorthand OUTSIDE a class is fine
    assert shorthand_in_class(r"[\\w]") == []                       # an escaped backslash then a letter w


def test_no_published_schema_pattern_has_a_shorthand_inside_a_character_class():
    offenders = []
    for model in _all_models():
        for path, pat in _patterns(model.model_json_schema()):
            for cls in shorthand_in_class(pat):
                offenders.append(f"{model.__name__}{path}: {cls}")
    assert not offenders, "grammar-incompatible patterns:\n  " + "\n  ".join(offenders)


def test_volid_still_accepts_and_rejects_the_same_names():
    ok = ["local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst", "local:iso/debian-12.iso", "tank_1:vztmpl/a+b/c.d_e-f", "s:0x/9"]
    no = ["", "local", "local:", ":vztmpl/x", "local:/x", "-local:x", "local:vz tmpl/x", "local:x;y", "local:x\ny", "lo$cal:x", "local:é/x"]
    rx = re.compile(_VOLID)
    assert all(rx.fullmatch(s) for s in ok), [s for s in ok if not rx.fullmatch(s)]
    assert not any(rx.fullmatch(s) for s in no), [s for s in no if rx.fullmatch(s)]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
