"""Text form of the Windows global shortcut, e.g. ``ctrl+alt+d`` (pure, no Win32).

Modifiers: ctrl, alt, shift, win. Key: a letter, a digit, F1–F24 or one of NAMED_KEYS.
At least one modifier is required, except for F-keys and the rarely used keys in
SOLO_KEYS, so ordinary typing is never taken over. Keys Windows already uses (e.g.
Win+H) are taken over while STT runs (stt/win32.py KeyboardHook), except RESERVED.
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT = "ctrl+alt+d"
# RegisterHotKey modifier flags
MODIFIERS = {"ctrl": 0x2, "alt": 0x1, "shift": 0x4, "win": 0x8}
MODIFIER_ALIASES = {"control": "ctrl", "meta": "win", "super": "win", "windows": "win"}
MODIFIER_ORDER = ("ctrl", "alt", "shift", "win")
# Windows virtual-key codes
NAMED_KEYS = {
    "space": 0x20,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "insert": 0x2D,
    "delete": 0x2E,
    "pause": 0x13,
    "scrolllock": 0x91,
    "capslock": 0x14,
    "printscreen": 0x2C,
}
SOLO_KEYS = {"pause", "scrolllock"}
# Handled by Windows below any program (the secure attention sequence, lock screen).
RESERVED = {"win+l", "ctrl+alt+delete"}
LABELS = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win"}


@dataclass(frozen=True)
class Hotkey:
    modifiers: int  # RegisterHotKey flags
    vk: int  # virtual-key code
    text: str  # normalized, e.g. "ctrl+alt+d"
    label: str  # shown to the user, e.g. "Ctrl+Alt+D"


def _key_code(key: str) -> int | None:
    if len(key) == 1 and (key.isascii() and key.isalnum()):
        return ord(key.upper())
    if key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        return 0x70 + int(key[1:]) - 1
    return NAMED_KEYS.get(key)


def parse(text: str) -> Hotkey:
    """Parse ``ctrl+alt+d`` (any case, spaces allowed); ValueError with a message for the user."""
    parts = [p.strip().lower() for p in text.replace(" ", "").split("+")]
    if not text.strip() or any(not p for p in parts):
        raise ValueError("Write the keys joined with +, for example ctrl+alt+d")
    *mods, key = parts
    names = []
    for mod in mods:
        name = MODIFIER_ALIASES.get(mod, mod)
        if name not in MODIFIERS:
            raise ValueError(f"Unknown modifier '{mod}': use ctrl, alt, shift or win")
        if name in names:
            raise ValueError(f"'{mod}' is given twice")
        names.append(name)
    vk = _key_code(key)
    if vk is None:
        raise ValueError(f"Unknown key '{key}': use a letter, a digit, F1–F24 or a key such as insert")
    is_function = key.startswith("f") and len(key) > 1
    if not names and not (is_function or key in SOLO_KEYS):
        raise ValueError("Add ctrl, alt, shift or win, so normal typing is not taken over")
    ordered = [m for m in MODIFIER_ORDER if m in names]
    if "+".join([*ordered, key]) in RESERVED:
        raise ValueError("Windows keeps this combination for itself; no program can use it")
    flags = 0
    for name in ordered:
        flags |= MODIFIERS[name]
    key_label = key.upper() if len(key) <= 3 else key.capitalize()
    return Hotkey(
        modifiers=flags,
        vk=vk,
        text="+".join([*ordered, key]),
        label="+".join([*(LABELS[m] for m in ordered), key_label]),
    )
