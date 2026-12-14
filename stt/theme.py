"""Look of the Tk windows: a flat style on ttk's "clam" theme, light or dark.

Fonts are sized in pixels (negative Tk sizes) times the display scale, so the result
does not depend on what Tk believes the screen's DPI is.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

LIGHT = {
    "bg": "#f4f5f7",
    "card": "#ffffff",
    "fg": "#1f2328",
    "muted": "#667085",
    "border": "#d0d5dd",
    "field": "#ffffff",
    "hover": "#e9ecf1",
    "accent": "#3b6fe0",
    "accent_hover": "#2f5cc4",
    "accent_fg": "#ffffff",
    "ok": "#1a7f37",
    "warn": "#9a6700",
    "danger": "#cf222e",
}
DARK = {
    "bg": "#1c1e22",
    "card": "#25282e",
    "fg": "#e6e8eb",
    "muted": "#9aa3af",
    "border": "#3b4049",
    "field": "#16181b",
    "hover": "#30343c",
    "accent": "#5b8def",
    "accent_hover": "#7aa2f5",
    "accent_fg": "#ffffff",
    "ok": "#3fb950",
    "warn": "#d29922",
    "danger": "#f85149",
}


def fonts(root: tk.Misc, scale: float) -> dict[str, tkfont.Font]:
    family = tkfont.nametofont("TkDefaultFont").actual("family")
    mono = tkfont.nametofont("TkFixedFont").actual("family")

    def make(px: float, weight: str = "normal", fam: str = family) -> tkfont.Font:
        return tkfont.Font(root=root, family=fam, size=-round(px * scale), weight=weight)

    return {
        "body": make(13),
        "small": make(11),
        "bold": make(13, "bold"),
        "title": make(18, "bold"),
        "mono": make(12, fam=mono),
    }


def apply(root: tk.Misc, palette: dict[str, str], scale: float) -> dict[str, tkfont.Font]:
    """Style every ttk widget of ``root``; returns the fonts (keep a reference)."""
    c, f = palette, fonts(root, scale)

    def px(n: float) -> int:
        return round(n * scale)

    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
        tkfont.nametofont(name).configure(family=f["body"].actual("family"), size=-px(13))
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(
        ".",
        background=c["bg"],
        foreground=c["fg"],
        font=f["body"],
        bordercolor=c["border"],
        lightcolor=c["bg"],
        darkcolor=c["bg"],
        troughcolor=c["hover"],
        focuscolor=c["accent"],
        selectbackground=c["accent"],
        selectforeground=c["accent_fg"],
        insertcolor=c["fg"],
    )
    style.configure("TFrame", background=c["bg"])
    style.configure("Card.TFrame", background=c["card"])
    style.configure("TLabel", background=c["bg"])
    for prefix, bg in (("", c["bg"]), ("Card.", c["card"])):
        style.configure(f"{prefix}TLabel", background=bg, foreground=c["fg"])
        style.configure(f"{prefix}Muted.TLabel", background=bg, foreground=c["muted"], font=f["small"])
        style.configure(f"{prefix}Bold.TLabel", background=bg, font=f["bold"])
        style.configure(f"{prefix}Error.TLabel", background=bg, foreground=c["danger"], font=f["small"])
        style.configure(f"{prefix}Warn.TLabel", background=bg, foreground=c["warn"], font=f["small"])
        style.configure(f"{prefix}Mono.TLabel", background=bg, font=f["mono"])
    style.configure("Title.TLabel", font=f["title"])

    style.configure(
        "TButton",
        background=c["hover"],
        foreground=c["fg"],
        bordercolor=c["border"],
        lightcolor=c["hover"],
        darkcolor=c["hover"],
        padding=(px(14), px(6)),
        relief="flat",
        focusthickness=0,
    )
    style.map(
        "TButton",
        background=[("disabled", c["bg"]), ("active", c["border"])],
        lightcolor=[("active", c["border"])],
        darkcolor=[("active", c["border"])],
        foreground=[("disabled", c["muted"])],
        bordercolor=[("focus", c["accent"])],
    )
    style.configure(
        "Accent.TButton",
        background=c["accent"],
        foreground=c["accent_fg"],
        bordercolor=c["accent"],
        lightcolor=c["accent"],
        darkcolor=c["accent"],
        font=f["bold"],
    )
    style.map(
        "Accent.TButton",
        background=[("disabled", c["border"]), ("active", c["accent_hover"])],
        lightcolor=[("disabled", c["border"]), ("active", c["accent_hover"])],
        darkcolor=[("disabled", c["border"]), ("active", c["accent_hover"])],
        bordercolor=[("disabled", c["border"]), ("active", c["accent_hover"])],
        foreground=[("disabled", c["muted"])],
    )
    style.configure("Danger.TButton", foreground=c["danger"])

    for name in ("TEntry", "TCombobox"):
        style.configure(
            name,
            fieldbackground=c["field"],
            foreground=c["fg"],
            bordercolor=c["border"],
            lightcolor=c["field"],
            darkcolor=c["field"],
            padding=(px(8), px(5)),
            arrowcolor=c["fg"],
            arrowsize=px(14),
        )
        style.map(
            name,
            bordercolor=[("focus", c["accent"])],
            lightcolor=[("focus", c["accent"])],
            fieldbackground=[("readonly", c["field"]), ("disabled", c["bg"])],
            foreground=[("disabled", c["muted"])],
            selectbackground=[("readonly", c["field"])],
            selectforeground=[("readonly", c["fg"])],
            background=[("active", c["hover"]), ("!active", c["card"])],
        )
    root.option_add("*TCombobox*Listbox.background", c["field"])
    root.option_add("*TCombobox*Listbox.foreground", c["fg"])
    root.option_add("*TCombobox*Listbox.selectBackground", c["accent"])
    root.option_add("*TCombobox*Listbox.selectForeground", c["accent_fg"])
    root.option_add("*TCombobox*Listbox.font", f["body"])

    for name in ("TCheckbutton", "TRadiobutton"):
        for prefix, bg in (("", c["bg"]), ("Card.", c["card"])):
            style.configure(
                f"{prefix}{name}",
                background=bg,
                foreground=c["fg"],
                indicatorbackground=c["field"],
                indicatorforeground=c["accent_fg"],
                indicatorsize=px(16),
                indicatormargin=px(4),
                padding=px(2),
                upperbordercolor=c["border"],
                lowerbordercolor=c["border"],
            )
            style.map(
                f"{prefix}{name}",
                background=[("active", bg)],
                indicatorbackground=[("selected", c["accent"])],
                upperbordercolor=[("selected", c["accent"])],
                lowerbordercolor=[("selected", c["accent"])],
            )

    style.configure(
        "TNotebook",
        background=c["bg"],
        bordercolor=c["border"],
        lightcolor=c["card"],
        darkcolor=c["card"],
        tabmargins=(0, 0, 0, 0),
    )
    style.configure(
        "TNotebook.Tab",
        background=c["bg"],
        foreground=c["muted"],
        bordercolor=c["border"],
        lightcolor=c["bg"],
        darkcolor=c["bg"],
        focuscolor=c["bg"],
        padding=(px(16), px(7)),
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", c["card"])],
        lightcolor=[("selected", c["card"])],
        focuscolor=[("selected", c["card"])],
        foreground=[("selected", c["fg"])],
        padding=[("selected", (px(16), px(7)))],
    )
    style.configure(
        "Horizontal.TProgressbar",
        background=c["accent"],
        troughcolor=c["hover"],
        bordercolor=c["hover"],
        lightcolor=c["accent"],
        darkcolor=c["accent"],
        thickness=px(8),
    )
    style.configure("TSeparator", background=c["border"])
    return f
