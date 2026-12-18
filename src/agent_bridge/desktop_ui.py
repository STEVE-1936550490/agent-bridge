"""Shared Tk presentation for the two desktop panels."""

from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any

FONT = {"darwin": "PingFang SC", "win32": "Microsoft YaHei UI"}.get(
    sys.platform, "Noto Sans CJK SC"
)
INK = "#142c3a"
MUTED = "#596f80"
TEAL = "#006e65"
MINT = "#e4f6f1"
PAPER = "#f1f5f7"
LINE = "#d5e0e5"
WHITE = "#ffffff"
ERROR = "#ab343d"


def label(
    parent: tk.Misc,
    text: str = "",
    size: int = 14,
    color: str = INK,
    bold: bool = False,
    **options: Any,
) -> tk.Label:
    return tk.Label(
        parent,
        text=text,
        fg=color,
        bg=parent.cget("background"),
        anchor="w",
        padx=0,
        pady=0,
        font=(FONT, -size, "bold" if bold else "normal"),
        **options,
    )


def _rounded(canvas: tk.Canvas, width: int, height: int, radius: int, color: str) -> None:
    x, y, r = width - 1, height - 1, radius
    canvas.create_polygon(
        r,
        0,
        x - r,
        0,
        x,
        0,
        x,
        r,
        x,
        y - r,
        x,
        y,
        x - r,
        y,
        r,
        y,
        0,
        y,
        0,
        y - r,
        0,
        r,
        0,
        0,
        fill=color,
        outline="",
        smooth=True,
        splinesteps=18,
    )


def card(parent: tk.Frame, column: int) -> tk.Frame:
    canvas = tk.Canvas(parent, bg=PAPER, highlightthickness=0, width=1, height=1)
    canvas.grid(row=1, column=column, sticky="nsew", padx=(0, 9) if column == 0 else (9, 0))

    def paint(event: tk.Event[tk.Canvas]) -> None:
        canvas.delete("all")
        _rounded(canvas, event.width, event.height, 18, WHITE)

    canvas.bind("<Configure>", paint)
    inside = tk.Frame(canvas, bg=WHITE)
    inside.pack(expand=True, fill="both", padx=24, pady=22)
    inside.columnconfigure(0, weight=1)
    return inside


def configure_icons(root: tk.Tk) -> tk.PhotoImage:
    """Tk copies the app icon, but the header image must live as long as the window."""
    assets = Path(__file__).with_name("assets")
    root.iconphoto(True, tk.PhotoImage(master=root, file=str(assets / "app.png")))
    return tk.PhotoImage(master=root, file=str(assets / "header.png"))


def heading(panel: tk.Frame, icon: tk.PhotoImage) -> tk.Label:
    header = tk.Frame(panel, bg=PAPER)
    header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 18))
    logo = tk.Label(header, image=icon, bg=PAPER, bd=0, highlightthickness=0, padx=0, pady=0)
    logo.pack(side="left", padx=(0, 12))
    label(header, "AgentBridge", 25, bold=True).pack(side="left")
    tk.Frame(header, width=1, height=18, bg="#c1d0d6").pack(side="left", padx=14)
    label(header, "本地模型网关", 14, MUTED).pack(side="left")
    badge = label(header, "●   待启动", 14, MUTED, True)
    badge.pack(side="right", padx=(0, 4))
    return badge


def step(parent: tk.Frame, row: int, number: int, text: str) -> None:
    title = tk.Frame(parent, bg=WHITE)
    title.grid(row=row, column=0, sticky="ew", pady=(17, 5))
    circle = tk.Canvas(title, width=24, height=24, highlightthickness=0, bg=WHITE)
    circle.pack(side="left", padx=(0, 9))
    circle.create_oval(0, 0, 23, 23, fill=MINT, outline="")
    circle.create_text(12, 11, text=str(number), fill=TEAL, font=(FONT, -13, "bold"))
    label(title, text, 15, INK, True).pack(side="left")


def _button_surface(root: tk.Tk, color: str) -> str:
    """A stretchable button background. Tk keeps the image for the window's lifetime."""
    name = "agentbridge_" + color[1:]
    if name not in root.tk.call("image", "names"):
        root.tk.call("image", "create", "photo", name, "-width", 15, "-height", 15)
        for row, inset in enumerate((5, 3, 2, 1, 1, 0)):
            root.tk.call(name, "put", color, "-to", inset, row, 15 - inset, 15 - row)
    return name


def configure_styles(root: tk.Tk) -> None:
    style = ttk.Style(root)
    # Use the same field, disabled and focus colours in light and dark OS themes.
    style.theme_use("clam")
    root.option_add("*TCombobox*Listbox.font", (FONT, -14))
    root.option_add("*TCombobox*Listbox.selectBackground", TEAL)
    root.option_add("*TCombobox*Listbox.selectForeground", WHITE)
    # The clam thumb stays visible even with automatic system scrollbars.
    style.layout(
        "Model.Vertical.TScrollbar",
        [
            (
                "Vertical.Scrollbar.trough",
                {
                    "sticky": "nswe",
                    "children": [("Vertical.Scrollbar.thumb", {"sticky": "nswe"})],
                },
            )
        ],
    )
    style.configure(
        "Model.Vertical.TScrollbar",
        troughcolor=PAPER,
        background="#54968e",
        bordercolor=PAPER,
        lightcolor=PAPER,
        darkcolor=PAPER,
        arrowsize=16,
        gripcount=0,
        width=16,
        relief="flat",
    )
    style.map("Model.Vertical.TScrollbar", background=[("pressed", "#005b54"), ("active", TEAL)])
    for kind in ("TEntry", "TCombobox"):
        style.configure(
            kind,
            padding=(9, 6),
            bordercolor=LINE,
            lightcolor=WHITE,
            darkcolor=WHITE,
            fieldbackground=WHITE,
            foreground=INK,
            insertcolor=INK,
            background=PAPER,
            selectbackground=TEAL,
            selectforeground=WHITE,
            arrowcolor=TEAL,
            arrowsize=20,
        )
        style.map(
            kind,
            bordercolor=[("focus", TEAL), ("!focus", LINE)],
            foreground=[("disabled", MUTED), ("readonly", MUTED)],
            fieldbackground=[("disabled", PAPER), ("readonly", PAPER)],
            background=[("active", MINT), ("!active", PAPER)],
        )
    for name, fg, bg, active in [
        ("Start", WHITE, TEAL, "#005b54"),
        ("Stop", ERROR, "#ffedef", "#ffe1e3"),
        ("Secondary", TEAL, MINT, "#cfede6"),
        ("Segment", MUTED, PAPER, "#e5edef"),
        ("Selected", WHITE, TEAL, "#005b54"),
    ]:
        key = f"{name}.TButton"
        surface = f"{name}.surface"
        if surface not in style.element_names():
            style.element_create(
                surface,
                "image",
                _button_surface(root, bg),
                ("active", "!disabled", _button_surface(root, active)),
                border=7,
                padding=0,
                sticky="nsew",
            )
            layout = style.layout("TButton")[0][1]
            assert layout is not None
            style.layout(key, [(surface, {"sticky": "nsew", "children": layout["children"]})])
        large = name in ("Start", "Stop")
        style.configure(
            key,
            font=(FONT, -15 if large else -13, "bold"),
            padding=(10, 9 if large else 6),
            anchor="center",
            relief="flat",
            borderwidth=0,
            focusthickness=1,
            focuscolor=fg,
            background=WHITE,
            foreground=fg,
        )
        style.map(
            key,
            background=[("active", WHITE), ("!active", WHITE)],
            foreground=[("disabled", fg), ("!disabled", fg)],
        )
    style.configure(
        "TCheckbutton",
        font=(FONT, -13),
        background=WHITE,
        foreground=MUTED,
        indicatorbackground=WHITE,
        indicatorforeground=WHITE,
    )
    style.map(
        "TCheckbutton", background=[("active", WHITE)], indicatorbackground=[("selected", TEAL)]
    )


class ModelPopup(tk.Frame):
    """In-window picker. Aqua's native combobox menu has no draggable thumb."""

    def __init__(self, root: tk.Tk, box: ttk.Combobox):
        super().__init__(root, bg=TEAL, padx=1, pady=1)
        self.root = root
        self.box = box
        self._outside: str | None = None
        self.rows = tk.Listbox(
            self,
            font=(FONT, -15),
            height=8,
            width=1,
            exportselection=False,
            activestyle="none",
            borderwidth=0,
            highlightthickness=0,
            bg=WHITE,
            fg=INK,
            selectbackground=TEAL,
            selectforeground=WHITE,
            selectborderwidth=2,
            relief="flat",
        )
        self.scrollbar = ttk.Scrollbar(
            self,
            orient="vertical",
            command=self.rows.yview,
            style="Model.Vertical.TScrollbar",
            takefocus=False,
        )
        self.rows.configure(yscrollcommand=self.scrollbar.set)
        self.rows.pack(side="left", fill="both", expand=True, padx=(4, 0), pady=3)
        self.scrollbar.pack(side="right", fill="y", padx=2, pady=2)
        self.rows.bind("<ButtonRelease-1>", self._choose)
        self.rows.bind("<Return>", self._choose)
        self.rows.bind("<KP_Enter>", self._choose)
        self.rows.bind("<Escape>", self._cancel)
        self.rows.bind("<FocusOut>", self._focus_out)
        box.bind("<Configure>", lambda _: self.hide(), add="+")
        self.bind("<Destroy>", lambda _: self._unbind())

    def show(self) -> None:
        values = self.box["values"]
        if not values or self.box.instate(["disabled"]):
            return
        self.rows.delete(0, tk.END)
        self.rows.insert(tk.END, *values)
        self.rows.configure(height=min(8, len(values)))
        current = max(0, self.box.current())
        self.rows.selection_set(current)
        self.rows.activate(current)
        self.update_idletasks()
        x = self.box.winfo_rootx() - self.root.winfo_rootx()
        top = self.box.winfo_rooty() - self.root.winfo_rooty()
        y = top + self.box.winfo_height() + 2
        if y + self.winfo_reqheight() > self.root.winfo_height():
            y = max(0, top - self.winfo_reqheight() - 2)
        self.place(x=x, y=y, width=self.box.winfo_width())
        self.lift()
        self.update_idletasks()
        self.rows.see(current)
        self.rows.focus_set()
        if not self._outside:
            self._outside = self.root.bind("<ButtonPress-1>", self._outside_click, add="+")

    def _outside_click(self, event: tk.Event[tk.Misc]) -> None:
        if event.widget not in (self, self.rows, self.scrollbar):
            self.hide()

    def _focus_out(self, _event: tk.Event[tk.Listbox]) -> None:
        if self.root.focus_get() != self.scrollbar:
            self.hide()

    def _unbind(self) -> None:
        if self._outside:
            self.root.unbind("<ButtonPress-1>", self._outside)
            self._outside = None

    def hide(self) -> None:
        self._unbind()
        self.place_forget()

    def _cancel(self, _event: tk.Event[tk.Listbox]) -> str:
        self.hide()
        self.box.focus_set()
        return "break"

    def _choose(self, event: tk.Event[tk.Listbox]) -> str:
        selected = self.rows.curselection()  # type: ignore[no-untyped-call]
        if selected and self.box["values"] and not self.box.instate(["disabled"]):
            self.box.current(selected[0])
            self.box.event_generate("<<ComboboxSelected>>")
        return self._cancel(event)
