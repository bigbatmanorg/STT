"""The Settings window (Tk/ttk). All methods run on the Tk thread; slow work
(test, shortcut dialog, microphone list) runs on a thread and reports back through
``service.ui``."""

from __future__ import annotations

import io
import sys
import threading
import tkinter as tk
import wave
from collections.abc import Callable
from dataclasses import replace
from tkinter import ttk
from typing import TYPE_CHECKING, Any

from . import APP_ID, APP_NAME, VERSION, AppError, icon, mics, theme
from .config import Config, clean, validate
from .engines import DownloadStatus
from .shortcut import WindowsShortcut

if TYPE_CHECKING:
    from .app import Service

SOURCE_CHOICES = {"remote": "Remote server", "local": "Local model"}
PASTE_CHOICES = {
    "ctrl+v": "Ctrl+V",
    "ctrl+shift+v": "Ctrl+Shift+V (terminals)",
    "shift+insert": "Shift+Insert",
}
WIDTH = 520
TEXT_FIELDS = ("base_url", "api_key", "model", "language")


def silence_wav(seconds: float = 1.0, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def mode_label(cfg: Config) -> str:
    """The recognition mode a saved config uses, e.g. "Local model · real-time"."""
    source = SOURCE_CHOICES["local" if cfg.source == "local" else "remote"]
    return f"{source} · real-time" if cfg.realtime else source


def toggle_command() -> str:
    from .install import launcher

    return " ".join([*launcher(), "toggle"])


class SettingsWindow:
    def __init__(self, service: Service, root: tk.Misc, palette: dict[str, str], scale: float):
        self.service = service
        self.palette = palette
        self.scale = scale
        self.mics: list[mics.Microphone] = [mics.Microphone("", "System default")]
        cfg = service.store.get()
        self.vars: dict[str, tk.Variable] = {
            **{name: tk.StringVar(root, getattr(cfg, name)) for name in TEXT_FIELDS},
            "source": tk.StringVar(root, cfg.source),
            "realtime": tk.BooleanVar(root, cfg.realtime),
            "paste_keys": tk.StringVar(root, PASTE_CHOICES.get(cfg.paste_keys, "Ctrl+V")),
            "microphone": tk.StringVar(root, "System default"),
            "hotkey": tk.StringVar(root, cfg.hotkey),
        }
        self.errors: dict[str, tuple[ttk.Label, tk.Widget | None]] = {}  # label, shown after
        self.top = tk.Toplevel(root, class_=APP_ID)  # the taskbar finds the menu entry by it
        self.top.withdraw()
        self.top.title(f"{APP_NAME} settings")
        self.top.configure(bg=palette["bg"])
        self.top.resizable(False, False)
        self.top.protocol("WM_DELETE_WINDOW", self.hide)
        self.top.bind("<Escape>", lambda event: self.hide())
        self._build()
        self._source_changed()
        self.set_status(service.status)
        self.set_model(service.model_status)
        self.set_shortcut(service.shortcut_text)
        if sys.platform == "win32":
            self._place_on_windows()

    def _place_on_windows(self) -> None:
        """Centred above the taskbar: Windows' own cascade puts a window this tall
        partly under it. Dark title bar with the dark style."""
        from . import win32

        self.top.update_idletasks()
        x, y, width, height = win32.work_area()
        title_bar = self.px(32)
        left = x + (width - self.top.winfo_reqwidth()) // 2
        top = y + max(0, (height - self.top.winfo_reqheight() - title_bar) // 2)
        self.top.geometry(f"+{left}+{top}")
        if self.palette is theme.DARK:
            win32.dark_title_bar(int(self.top.wm_frame(), 16))

    def px(self, n: float) -> int:
        return round(n * self.scale)

    # ------------------------------------------------------------ building

    def _build(self) -> None:
        px = self.px
        outer = ttk.Frame(self.top, padding=px(18))
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, minsize=px(WIDTH))

        head = ttk.Frame(outer)
        head.grid(sticky="ew")
        head.columnconfigure(1, weight=1)
        self.logo = tk.PhotoImage(master=self.top, data=icon.png(icon.BLUE, px(28)))
        ttk.Label(
            head,
            text=f" {APP_NAME}",
            style="Title.TLabel",
            image=self.logo,
            compound="left",
        ).grid(row=0, column=0, sticky="w")
        self.in_use = ttk.Label(head, style="Muted.TLabel")
        self.in_use.grid(row=0, column=1, sticky="e")
        self.dot = tk.Canvas(head, width=px(10), height=px(10), bg=self.palette["bg"], highlightthickness=0)
        self.dot.grid(row=1, column=0, sticky="w", pady=(px(6), 0))
        self.dot_item = self.dot.create_oval(0, 0, px(10), px(10), outline="")
        self.status = ttk.Label(head, wraplength=px(WIDTH - 20), justify="left")
        self.status.grid(row=1, column=0, columnspan=2, sticky="w", padx=(px(18), 0), pady=(px(6), 0))
        if self.service.store.warning:
            ttk.Label(outer, text=self.service.store.warning, style="Warn.TLabel", wraplength=px(WIDTH)).grid(
                sticky="w", pady=(px(8), 0)
            )

        book = ttk.Notebook(outer)
        book.grid(sticky="ew", pady=(px(14), 0))
        recognition = ttk.Frame(book, style="Card.TFrame", padding=px(16))
        general = ttk.Frame(book, style="Card.TFrame", padding=px(16))
        book.add(recognition, text="Recognition")
        book.add(general, text="Microphone and shortcut")
        self._build_recognition(recognition)
        self._build_general(general)

        buttons = ttk.Frame(outer)
        buttons.grid(sticky="ew", pady=(px(14), 0))
        buttons.columnconfigure(2, weight=1)
        ttk.Button(buttons, text="Save", style="Accent.TButton", command=self.save).grid(row=0, column=0)
        self.test_button = ttk.Button(buttons, text="Test", command=self.test)
        self.test_button.grid(row=0, column=1, padx=px(8))
        ttk.Button(buttons, text=f"Quit {APP_NAME}", command=self.service.stop).grid(row=0, column=3)
        self.result = ttk.Label(outer, style="Muted.TLabel", wraplength=px(WIDTH), justify="left")
        self.result.grid(sticky="w", pady=(px(10), 0))
        ttk.Label(
            outer,
            text=f"Closing this window keeps {APP_NAME} running. Version {VERSION}.",
            style="Muted.TLabel",
        ).grid(sticky="w", pady=(px(4), 0))

    def _field(self, parent: ttk.Frame, name: str, label: str, widget: tk.Widget, hint: str = "") -> None:
        """Label above, widget, then the hint or error line; packed top to bottom."""
        ttk.Label(parent, text=label, style="Card.TLabel").pack(anchor="w", pady=(self.px(10), self.px(3)))
        widget.pack(fill="x")
        last = widget
        if hint:
            last = ttk.Label(parent, text=hint, style="Card.Muted.TLabel")
            last.pack(anchor="w", pady=(self.px(2), 0))
        self.errors[name] = (ttk.Label(parent, style="Card.Error.TLabel"), last)

    def _build_recognition(self, tab: ttk.Frame) -> None:
        px, v = self.px, self.vars
        row = ttk.Frame(tab, style="Card.TFrame")
        row.pack(fill="x")
        for value, label in SOURCE_CHOICES.items():
            ttk.Radiobutton(
                row,
                text=label,
                value=value,
                variable=v["source"],
                style="Card.TRadiobutton",
                command=self._source_changed,
            ).pack(side="left", padx=(0, px(18)))
        ttk.Checkbutton(
            tab,
            text="Real-time: recognize while you speak and show the words",
            variable=v["realtime"],
            style="Card.TCheckbutton",
            command=self._source_changed,
        ).pack(anchor="w", pady=(px(8), 0))
        self.unsaved = ttk.Label(tab, text="Not in use yet: press Save to switch.", style="Card.Warn.TLabel")

        self.remote = ttk.Frame(tab, style="Card.TFrame")
        self._field(
            self.remote,
            "base_url",
            "API base URL",
            ttk.Entry(self.remote, textvariable=v["base_url"]),
            "OpenAI-compatible, e.g. https://api.openai.com/v1",
        )
        self._field(
            self.remote,
            "api_key",
            "API key (empty if none)",
            ttk.Entry(self.remote, textvariable=v["api_key"], show="•"),
        )
        self._field(
            self.remote,
            "model",
            "Model (the real-time model if real-time is on)",
            ttk.Entry(self.remote, textvariable=v["model"]),
        )

        self.local = ttk.Frame(tab, style="Card.TFrame")
        models = self.service.models
        m = models.manifest
        ttk.Label(
            self.local,
            text=f"{m.data.get('display_name', m.model_id)} · licence {m.data.get('license', '')}",
            style="Card.Bold.TLabel",
        ).pack(anchor="w", pady=(px(12), 0))
        self.model_message = ttk.Label(
            self.local, style="Card.TLabel", wraplength=px(WIDTH - 40), justify="left"
        )
        self.model_message.pack(anchor="w", pady=(px(4), 0))
        self.model_bar = ttk.Progressbar(self.local, maximum=100)
        self.model_buttons = ttk.Frame(self.local, style="Card.TFrame")
        self.model_buttons.pack(anchor="w", pady=(px(8), 0))
        self.model_get = ttk.Button(self.model_buttons, command=self.service.download.start)
        self.model_stop = ttk.Button(self.model_buttons, text="Cancel", command=self.service.download.cancel)
        self.model_drop = ttk.Button(
            self.model_buttons, text="Remove model", style="Danger.TButton", command=self.service.remove_model
        )
        ttk.Label(self.local, text=f"Stored in {models.root}", style="Card.Muted.TLabel").pack(
            anchor="w", pady=(px(8), 0)
        )

        self.common = ttk.Frame(tab, style="Card.TFrame")
        self._field(
            self.common,
            "language",
            "Language",
            ttk.Entry(self.common, textvariable=v["language"], width=8),
            "Two letters such as en or cs; empty = detect",
        )
        self.errors["source"] = (ttk.Label(tab, style="Card.Error.TLabel"), None)

    def _build_general(self, tab: ttk.Frame) -> None:
        px, v = self.px, self.vars
        ttk.Label(tab, text="Microphone", style="Card.TLabel").pack(anchor="w", pady=(0, px(3)))
        row = ttk.Frame(tab, style="Card.TFrame")
        row.pack(fill="x")
        self.mic_box = ttk.Combobox(row, textvariable=v["microphone"], state="readonly")
        self.mic_box.pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Refresh", command=self.refresh_mics).pack(side="left", padx=(px(8), 0))
        hint = ttk.Label(
            tab,
            text="System default follows the microphone chosen in the desktop's sound settings.",
            style="Card.Muted.TLabel",
        )
        hint.pack(anchor="w", pady=(px(2), 0))
        self.errors["microphone"] = (ttk.Label(tab, style="Card.Error.TLabel"), hint)

        self._field(
            tab,
            "paste_keys",
            "Paste with",
            ttk.Combobox(
                tab, textvariable=v["paste_keys"], values=list(PASTE_CHOICES.values()), state="readonly"
            ),
        )

        ttk.Separator(tab).pack(fill="x", pady=(px(16), px(4)))
        ttk.Label(tab, text="Shortcut", style="Card.Bold.TLabel").pack(anchor="w", pady=(px(8), 0))
        self.shortcut_line = ttk.Label(tab, style="Card.TLabel", wraplength=px(WIDTH - 40), justify="left")
        self.shortcut_line.pack(anchor="w", pady=(px(4), 0))
        windows = isinstance(self.service.shortcut, WindowsShortcut)
        if windows:
            self._field(
                tab,
                "hotkey",
                "Shortcut keys",
                ttk.Entry(tab, textvariable=v["hotkey"]),
                "For example ctrl+alt+d, ctrl+shift+space or f9; saved with Save",
            )
        else:
            ttk.Label(
                tab,
                text="Press it once to record, again to transcribe and paste. "
                "“Set up shortcut” opens the desktop's dialog where you choose the key.",
                style="Card.Muted.TLabel",
                wraplength=px(WIDTH - 40),
                justify="left",
            ).pack(anchor="w", pady=(px(2), 0))
            self.shortcut_button = ttk.Button(tab, text="Set up shortcut", command=self.setup_shortcut)
            self.shortcut_button.pack(anchor="w", pady=(px(8), 0))
        ttk.Label(tab, text="Or bind any shortcut to this command:", style="Card.Muted.TLabel").pack(
            anchor="w", pady=(px(12), 0)
        )
        command = ttk.Entry(tab, font=self.service.fonts["mono"])
        command.insert(0, toggle_command())
        command.configure(state="readonly")
        command.pack(fill="x", pady=(px(3), 0))

    # ------------------------------------------------------------ state shown

    def show(self) -> None:
        self.refresh_mics()
        self.top.deiconify()
        self.top.lift()
        self.top.focus_force()

    def hide(self) -> None:
        self.top.withdraw()

    def set_status(self, text: str) -> None:
        p = self.palette
        color = p["warn"] if text.startswith("Not set up") else p["ok"]
        self.dot.itemconfigure(self.dot_item, fill=color)
        self.status.configure(text=text)
        self.in_use.configure(text=f"In use: {mode_label(self.service.store.get())}")

    def set_shortcut(self, text: str) -> None:
        self.shortcut_line.configure(text=text)

    def set_model(self, s: DownloadStatus) -> None:
        px = self.px
        self.model_message.configure(text=s.message)
        self.model_bar.configure(value=s.percent)
        if s.state in ("downloading", "partial", "failed"):
            self.model_bar.pack(fill="x", pady=(px(8), 0), before=self.model_buttons)
        else:
            self.model_bar.pack_forget()
        for button, states in (
            (self.model_get, ("missing", "partial", "failed")),
            (self.model_stop, ("downloading",)),
            (self.model_drop, ("installed", "partial", "failed")),
        ):
            if s.state in states:
                button.pack(side="left", padx=(0, px(8)))
            else:
                button.pack_forget()
        self.model_get.configure(
            text="Resume download" if s.state in ("partial", "failed") else "Download model"
        )

    def _source_changed(self) -> None:
        px, saved = self.px, self.service.store.get()
        source, realtime = self.vars["source"].get(), bool(self.vars["realtime"].get())
        for frame in (self.unsaved, self.remote, self.local, self.common):
            frame.pack_forget()
        if source != saved.source or realtime != saved.realtime:
            self.unsaved.pack(anchor="w", pady=(px(6), 0))
        (self.local if source == "local" else self.remote).pack(fill="x")
        self.common.pack(fill="x")

    def _show_errors(self, errors: dict[str, str]) -> None:
        for name, (label, after) in self.errors.items():
            if name in errors:
                label.configure(text=errors[name])
                label.pack(anchor="w", **({"after": after} if after is not None else {}))
            else:
                label.pack_forget()

    # ------------------------------------------------------------ microphones

    def refresh_mics(self) -> None:
        def work() -> None:
            try:
                found, error = mics.list_microphones(), ""
            except AppError as exc:
                found, error = [mics.Microphone("", "System default")], str(exc)
            self.service.ui(lambda: self._set_mics(found, error))

        threading.Thread(target=work, name="stt-mics", daemon=True).start()

    def _set_mics(self, found: list[mics.Microphone], error: str) -> None:
        """Keep what the user picked in this window; else show the saved choice."""
        picked = self._mic_id() if len(self.mics) > 1 else self.service.store.get().microphone
        if picked and all(m.id != picked for m in found):
            found = [*found, mics.Microphone(picked, f"{picked} (not connected)")]
        self.mics = found
        self.mic_box.configure(values=[m.label for m in found])
        self.vars["microphone"].set(next(m.label for m in found if m.id == picked))
        self._show_errors({"microphone": error} if error else {})

    def _mic_id(self) -> str:
        label = self.vars["microphone"].get()
        return next((m.id for m in self.mics if m.label == label), "")

    # ------------------------------------------------------------ actions

    def read(self) -> Config:
        v, saved = self.vars, self.service.store.get()
        paste = next((k for k, label in PASTE_CHOICES.items() if label == v["paste_keys"].get()), "ctrl+v")
        return clean(
            replace(
                saved,
                **{name: str(v[name].get()) for name in TEXT_FIELDS},
                source=str(v["source"].get()),
                realtime=bool(v["realtime"].get()),
                paste_keys=paste,
                microphone=self._mic_id() if len(self.mics) > 1 else saved.microphone,
                hotkey=str(v["hotkey"].get()),
            )
        )

    def save(self) -> None:
        new, saved = self.read(), self.service.store.get()
        errors = validate(new)
        shortcut = self.service.shortcut
        if not errors and new.hotkey != saved.hotkey and isinstance(shortcut, WindowsShortcut):
            try:
                shortcut.change(new.hotkey)  # saved only when Windows accepted the keys
            except AppError as exc:
                errors["hotkey"] = str(exc)
        self._show_errors(errors)
        if errors:
            self.result.configure(text="Not saved: fix the marked fields.")
            return
        try:
            self.service.store.set(new)
        except OSError as exc:
            self.result.configure(text=f"Not saved: cannot write {self.service.store.path}: {exc.strerror}")
            return
        self.result.configure(text=f"Saved to {self.service.store.path}")
        self.service.settings_changed(new)
        self._source_changed()

    def _background(self, button: ttk.Button, work: Callable[[], str]) -> None:
        """Run ``work`` on a thread with ``button`` disabled; show its text or error."""
        button.state(["disabled"])

        def run() -> None:
            try:
                text = work()
            except AppError as exc:
                text = str(exc)
            except Exception as exc:  # shown, not lost in a thread
                text = f"Failed: {exc}"

            def done() -> None:
                button.state(["!disabled"])
                self.result.configure(text=text)

            self.service.ui(done)

        threading.Thread(target=run, name="stt-settings-work", daemon=True).start()

    def test(self) -> None:
        new = self.read()
        errors = validate(new)
        self._show_errors(errors)
        if errors:
            self.result.configure(text="Fix the marked fields first.")
            return
        where = "the local model" if new.source == "local" else "the server"
        self.result.configure(text=f"Sending one second of silence to {where}…")

        def work() -> str:
            try:
                return self.service.engines.test(new, silence_wav())
            except AppError as exc:
                return f"Test failed: {exc}"

        self._background(self.test_button, work)

    def setup_shortcut(self) -> None:
        shortcut: Any = self.service.shortcut
        if shortcut is None:
            self.result.configure(text="Global shortcuts are not supported on this system yet.")
            return
        self.result.configure(text="Waiting for the desktop's shortcut dialog…")

        def work() -> str:
            trigger = shortcut.bind()
            return f"Shortcut set: {trigger}" if trigger else "Bound, but no key was assigned."

        self._background(self.shortcut_button, work)
