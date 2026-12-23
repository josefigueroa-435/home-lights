"""Look of the app: the same palette and ttk styles as GENESYS 20 Live, plus a few light-specific widgets."""
from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

UI = {"page": "#f1f0ec", "surface": "#fcfcfb", "border": "#e1e0d9", "field": "#ffffff", "ink": "#0b0b0b",
      "ink2": "#52514e", "muted": "#898781", "axis": "#c3c2b7", "accent": "#2a78d6", "accent_hover": "#256abf",
      "accent_soft": "#e8f1fc", "header": "#1a1a19", "header_ink": "#f0efec", "header_muted": "#a6a59c",
      "button": "#f0efec", "button_hover": "#e6e5df", "danger": "#d03b3b"}
FONT = "Segoe UI"


def apply_style(root: tk.Misc) -> ttk.Style:
    root.configure(bg=UI["page"])
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        try:
            tkfont.nametofont(name).configure(family=FONT, size=10)
        except tk.TclError:
            pass
    root.option_add("*TCombobox*Listbox.font", (FONT, 10))
    root.option_add("*TCombobox*Listbox.background", UI["field"])
    root.option_add("*TCombobox*Listbox.selectBackground", UI["accent"])
    root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
    st = ttk.Style(root)
    st.theme_use("clam")
    S, B = UI["surface"], UI["border"]
    st.configure(".", background=S, foreground=UI["ink"], font=(FONT, 10), bordercolor=B, lightcolor=S,
                 darkcolor=S, troughcolor=UI["page"], focuscolor=UI["accent"], selectbackground=UI["accent"],
                 selectforeground="#ffffff")
    st.configure("Page.TFrame", background=UI["page"])
    st.configure("TLabel", background=S, foreground=UI["ink"])
    st.configure("PageText.TLabel", background=UI["page"], foreground=UI["ink2"])
    st.configure("Sub.TLabel", foreground=UI["ink2"])
    st.configure("Hint.TLabel", foreground=UI["muted"], font=(FONT, 9))
    st.configure("Name.TLabel", font=(FONT, 10, "bold"))
    st.configure("Value.TLabel", foreground=UI["ink2"], font=(FONT, 9), width=6, anchor="e")
    st.configure("CardTitle.TLabel", font=(FONT, 11, "bold"), foreground=UI["ink"])
    st.configure("Lead.TLabel", font=(FONT, 15, "bold"), foreground=UI["ink"])
    st.configure("Status.TLabel", background=UI["page"], foreground=UI["muted"], font=(FONT, 9))
    st.configure("TButton", background=UI["button"], foreground=UI["ink"], bordercolor=B,
                 lightcolor=UI["button"], darkcolor=UI["button"], padding=(10, 4), relief="flat")
    st.map("TButton", background=[("pressed", UI["axis"]), ("active", UI["button_hover"]),
                                  ("disabled", UI["page"])],
           foreground=[("disabled", UI["muted"])],
           lightcolor=[("active", UI["button_hover"])], darkcolor=[("active", UI["button_hover"])])
    st.configure("Accent.TButton", background=UI["accent"], foreground="#ffffff", bordercolor=UI["accent"],
                 lightcolor=UI["accent"], darkcolor=UI["accent"], font=(FONT, 10, "bold"), padding=(12, 6))
    st.map("Accent.TButton", background=[("pressed", "#1c5cab"), ("active", UI["accent_hover"]),
                                         ("disabled", UI["axis"])],
           lightcolor=[("active", UI["accent_hover"])], darkcolor=[("active", UI["accent_hover"])])
    st.configure("Scene.TButton", padding=(12, 6))
    st.configure("Link.TButton", background=S, foreground=UI["accent"], bordercolor=S, lightcolor=S,
                 darkcolor=S, padding=(2, 0), font=(FONT, 9))
    st.map("Link.TButton", background=[("active", UI["accent_soft"])],
           lightcolor=[("active", UI["accent_soft"])], darkcolor=[("active", UI["accent_soft"])])
    st.configure("PageLink.TButton", background=UI["page"], foreground=UI["accent"], bordercolor=UI["page"],
                 lightcolor=UI["page"], darkcolor=UI["page"], padding=(2, 0), font=(FONT, 9))
    st.map("PageLink.TButton", background=[("active", UI["accent_soft"])])
    for w in ("TEntry", "TCombobox"):
        st.configure(w, fieldbackground=UI["field"], bordercolor=UI["axis"], lightcolor=UI["field"],
                     darkcolor=UI["field"], arrowcolor=UI["ink2"], padding=(6, 4), insertcolor=UI["ink"])
        st.map(w, bordercolor=[("focus", UI["accent"])], lightcolor=[("focus", UI["accent"])],
               fieldbackground=[("disabled", UI["page"]), ("readonly", UI["field"])],
               foreground=[("disabled", UI["muted"])])
    st.configure("Horizontal.TScale", background=UI["button"], troughcolor=UI["border"], bordercolor=UI["axis"],
                 lightcolor=UI["button"], darkcolor=UI["button"], sliderlength=18, sliderthickness=18)
    st.map("Horizontal.TScale", background=[("active", UI["accent_soft"]), ("disabled", UI["page"])])
    st.configure("TScrollbar", background=UI["button"], troughcolor=UI["page"], bordercolor=UI["page"],
                 lightcolor=UI["button"], darkcolor=UI["button"], arrowcolor=UI["muted"], gripcount=0)
    return st


def card(parent, title: str, right=None, padx=(16, 16)):
    """A white card with a hairline border on the page background. Returns (inner frame, head frame)."""
    outer = tk.Frame(parent, bg=UI["border"], padx=1, pady=1)
    outer.pack(fill="x", padx=padx, pady=(0, 12))
    inner = ttk.Frame(outer, padding=(16, 12, 16, 14))
    inner.pack(fill="both", expand=True)
    head = ttk.Frame(inner)
    head.pack(fill="x", pady=(0, 8))
    ttk.Label(head, text=title, style="CardTitle.TLabel").pack(side="left")
    if right is not None:
        right(head)
    inner.outer = outer
    return inner


class Switch(tk.Canvas):
    """An on/off switch. Blue with the knob on the right = on. Always shown next to words saying On/Off."""
    W, H = 44, 24

    def __init__(self, parent, command=None, bg=UI["surface"]):
        super().__init__(parent, width=self.W, height=self.H, bg=bg, highlightthickness=0, cursor="hand2",
                         takefocus=1)
        self.command = command
        self.value = False
        self.enabled = True
        self.bind("<Button-1>", self._click)
        self.bind("<space>", self._click)
        self.bind("<Return>", self._click)
        self._draw()

    def _draw(self):
        self.delete("all")
        w, h, r = self.W, self.H, self.H // 2
        if not self.enabled:
            track = UI["border"]
        else:
            track = UI["accent"] if self.value else UI["axis"]
        for x in (r, w - r):
            self.create_oval(x - r, 0, x + r, h - 1, fill=track, outline=track)
        self.create_rectangle(r, 0, w - r, h - 1, fill=track, outline=track)
        kx = w - r if self.value else r
        self.create_oval(kx - r + 3, 3, kx + r - 3, h - 4, fill="#ffffff", outline="#ffffff")

    def set(self, value: bool):
        if bool(value) != self.value:
            self.value = bool(value)
            self._draw()

    def set_enabled(self, enabled: bool):
        if enabled != self.enabled:
            self.enabled = enabled
            self.configure(cursor="hand2" if enabled else "arrow")
            self._draw()

    def _click(self, _e=None):
        if not self.enabled:
            return
        self.set(not self.value)
        if self.command:
            self.command(self.value)


class Swatch(tk.Canvas):
    """A small colour square that opens the colour picker."""

    def __init__(self, parent, command=None, size=26):
        super().__init__(parent, width=size, height=size, bg=UI["surface"], highlightthickness=1,
                         highlightbackground=UI["axis"], cursor="hand2")
        self.size = size
        self.command = command
        self.bind("<Button-1>", lambda _e: command() if command else None)
        self.set(None)

    def set(self, rgb):
        self.delete("all")
        if rgb:
            self.create_rectangle(0, 0, self.size, self.size, fill="#%02x%02x%02x" % tuple(rgb), outline="")
        else:   # rainbow wedge = "pick a colour"
            cols = ["#e5484d", "#f5a524", "#f5d90a", "#30a46c", "#2a78d6", "#8e4ec6"]
            step = self.size / len(cols)
            for i, c in enumerate(cols):
                self.create_rectangle(i * step, 0, (i + 1) * step, self.size, fill=c, outline="")
