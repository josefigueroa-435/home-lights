"""Home Lights: control C by GE (Cync) Bluetooth lights from this laptop.

    python app.py           real lights over Bluetooth
    python app.py --demo    SIMULATED lights (no Bluetooth, no account)

First run: sign in to the Cync / C by GE account once (the app downloads the light list and the home's
Bluetooth key, never the password). After that it finds a light nearby and controls every light in the
home through it, without internet.
"""
from __future__ import annotations

import argparse
import logging
import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import colorchooser, messagebox, simpledialog, ttk

import cloud
import mesh as meshmod
import telink
import updater
from store import Store
from ui_style import FONT, UI, Swatch, Switch, apply_style, card
from version import __version__ as VERSION

APP_NAME = "Home Lights"
HERE = os.path.dirname(os.path.abspath(__file__))
SEND_DELAY_MS = 120         # sliders send at most this often while dragging
log = logging.getLogger("homelights")


def light_status_text(lt: meshmod.Light, connected: bool) -> str:
    if not connected:
        return "Not connected yet"
    if not lt.reachable:
        return "Not responding"
    if not lt.on:
        return "Off"
    parts = [f"On · {lt.brightness} %"]
    if lt.rgb_mode and lt.rgb:
        parts.append("colour")
    elif lt.temp is not None and lt.caps.get("temp"):
        parts.append(warmth_word(lt.temp))
    return " · ".join(parts)


def warmth_word(t: int) -> str:
    return "warm white" if t < 34 else ("neutral white" if t < 67 else "cool white")


class LightRow:
    """One light: name, what it is doing, on/off switch, brightness, warmth or colour."""

    def __init__(self, app: "App", parent, lt: meshmod.Light):
        self.app, self.id = app, lt.id
        self.frame = ttk.Frame(parent)
        self.frame.pack(fill="x", pady=4)
        f = self.frame
        f.columnconfigure(1, weight=1)
        name_box = ttk.Frame(f, width=210)
        name_box.grid(row=0, column=0, sticky="w")
        name_box.grid_propagate(False)
        name_box.configure(height=40)
        ttk.Label(name_box, text=lt.name, style="Name.TLabel").place(x=0, y=0)
        self.lbl_state = ttk.Label(name_box, text="", style="Hint.TLabel")
        self.lbl_state.place(x=0, y=20)

        ctl = ttk.Frame(f)
        ctl.grid(row=0, column=1, sticky="we")
        self.switch = Switch(ctl, command=lambda v: app.mesh.set_power(self.id, v))
        self.switch.pack(side="left", padx=(0, 14))
        self.v_bright = tk.DoubleVar(value=lt.brightness if lt.brightness > 0 else 100)
        self.s_bright = ttk.Scale(ctl, from_=1, to=100, variable=self.v_bright, length=170,
                                  command=lambda _v: app.debounce(("b", self.id), self._send_bright))
        if lt.caps.get("brightness", True):
            ttk.Label(ctl, text="☀", style="Hint.TLabel").pack(side="left")
            self.s_bright.pack(side="left", padx=(2, 0))
            self.lbl_bright = ttk.Label(ctl, text="", style="Value.TLabel")
            self.lbl_bright.pack(side="left", padx=(2, 12))
        else:
            self.lbl_bright = None
        self.s_temp = None
        if lt.caps.get("temp"):
            self.v_temp = tk.DoubleVar(value=lt.temp if lt.temp is not None else 50)
            ttk.Label(ctl, text="Warm", style="Hint.TLabel").pack(side="left")
            self.s_temp = ttk.Scale(ctl, from_=0, to=100, variable=self.v_temp, length=120,
                                    command=lambda _v: app.debounce(("t", self.id), self._send_temp))
            self.s_temp.pack(side="left", padx=4)
            ttk.Label(ctl, text="Cool", style="Hint.TLabel").pack(side="left", padx=(0, 12))
        self.swatch = None
        if lt.caps.get("rgb"):
            self.swatch = Swatch(ctl, command=self._pick_color)
            self.swatch.pack(side="left")
        for s in (self.s_bright, self.s_temp):
            if s is not None:
                s.bind("<ButtonPress-1>", lambda _e, s=s: app.dragging.add(s))
                s.bind("<ButtonRelease-1>", lambda _e, s=s: app.dragging.discard(s))
        self.update(lt)

    def _send_bright(self):
        self.app.mesh.set_brightness(self.id, round(self.v_bright.get()))

    def _send_temp(self):
        self.app.mesh.set_temp(self.id, round(self.v_temp.get()))

    def _pick_color(self):
        lt = self.app.mesh.lights.get(self.id)
        start = "#%02x%02x%02x" % tuple(lt.rgb) if lt and lt.rgb else "#ffffff"
        rgb, _hex = colorchooser.askcolor(color=start, title=f"Colour for {lt.name if lt else 'light'}",
                                          parent=self.app.root)
        if rgb:
            self.app.mesh.set_rgb(self.id, [int(v) for v in rgb])

    def update(self, lt: meshmod.Light):
        m = self.app.mesh
        connected = m.simulated or m.state == "connected"
        self.lbl_state.configure(text=light_status_text(lt, connected),
                                 foreground=UI["danger"] if connected and not lt.reachable else UI["muted"])
        self.switch.set(lt.on)
        if self.s_bright not in self.app.dragging and lt.on:
            self.v_bright.set(max(1, lt.brightness))
        if self.lbl_bright is not None:
            self.lbl_bright.configure(text=f"{round(self.v_bright.get())} %" if lt.on else "off")
        if self.s_temp is not None and self.s_temp not in self.app.dragging and lt.temp is not None:
            self.v_temp.set(lt.temp)
        if self.swatch is not None:
            self.swatch.set(lt.rgb if lt.rgb_mode else None)


class SignInDialog(tk.Toplevel):
    """Email + password, then the code Cync emails. The password only goes to Cync; it is never saved."""

    def __init__(self, app: "App"):
        super().__init__(app.root)
        self.app = app
        self.title("Sign in to Cync")
        self.configure(bg=UI["surface"])
        self.transient(app.root)
        self.resizable(False, False)
        f = ttk.Frame(self, padding=(22, 18, 22, 18))
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="Sign in to your Cync / C by GE account", style="CardTitle.TLabel").pack(anchor="w")
        ttk.Label(f, text="Use the same email and password as the Cync (or C by GE) phone app. This happens\n"
                          "once: the app downloads your light list and your home's Bluetooth key, then\n"
                          "works without the internet. Your password is not saved.",
                  style="Sub.TLabel", justify="left").pack(anchor="w", pady=(4, 12))
        self.v_email = tk.StringVar(value=app.settings.get("account", ""))
        self.v_pw = tk.StringVar()
        self.v_code = tk.StringVar()
        ttk.Label(f, text="Email").pack(anchor="w")
        self.e_email = ttk.Entry(f, textvariable=self.v_email, width=42)
        self.e_email.pack(anchor="w", fill="x", pady=(2, 8))
        ttk.Label(f, text="Password").pack(anchor="w")
        self.e_pw = ttk.Entry(f, textvariable=self.v_pw, show="•", width=42)
        self.e_pw.pack(anchor="w", fill="x", pady=(2, 8))
        self.code_box = ttk.Frame(f)
        self.lbl_code = ttk.Label(self.code_box, text="Code from the email Cync just sent")
        self.lbl_code.pack(anchor="w")
        self.e_code = ttk.Entry(self.code_box, textvariable=self.v_code, width=16)
        self.e_code.pack(anchor="w", pady=(2, 8))
        self.lbl_msg = ttk.Label(f, text="", style="Sub.TLabel", wraplength=380, justify="left")
        self.lbl_msg.pack(anchor="w", pady=(2, 8))
        btns = ttk.Frame(f)
        btns.pack(fill="x")
        self.btn_go = ttk.Button(btns, text="Sign in", style="Accent.TButton", command=self.submit)
        self.btn_go.pack(side="right")
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right", padx=(0, 8))
        self.bind("<Return>", lambda _e: self.submit())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.need_code = False
        self.busy = False
        (self.e_pw if self.v_email.get() else self.e_email).focus_set()
        self.update_idletasks()
        x = app.root.winfo_rootx() + (app.root.winfo_width() - self.winfo_width()) // 2
        y = app.root.winfo_rooty() + 80
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        try:
            self.grab_set()
        except tk.TclError:      # window not viewable yet (e.g. a hidden test window)
            pass

    def say(self, text, error=False):
        self.lbl_msg.configure(text=text, foreground=UI["danger"] if error else UI["ink2"])

    def submit(self):
        if self.busy:
            return
        email, pw = self.v_email.get().strip(), self.v_pw.get()
        code = self.v_code.get().strip() if self.need_code else None
        if self.need_code and not code:
            self.say("Type the code from the email.", error=True)
            return
        self.busy = True
        self.btn_go.state(["disabled"])
        self.say("Contacting Cync…")
        threading.Thread(target=self._work, args=(email, pw, code), daemon=True).start()

    def _work(self, email, pw, code):
        try:
            creds = self.app.cloud.sign_in(email, pw, code)
            self.app.later(lambda: self.say("Signed in. Downloading your lights…"))
            homes = self.app.cloud.fetch_homes(creds)
            cfg = self.app.cloud.homes_to_config(homes, account=email)
            self.app.later(lambda: self._done(cfg, email))
        except self.app.cloud.CodeNeeded:
            self.app.later(self._ask_code)
        except self.app.cloud.CloudError as e:
            self.app.later(lambda m=str(e): self._failed(m))
        except Exception as e:      # never leave the dialog stuck
            log.exception("sign-in failed")
            self.app.later(lambda m=f"{type(e).__name__}: {e}": self._failed(m))

    def _ask_code(self):
        self.busy = False
        self.need_code = True
        self.btn_go.state(["!disabled"])
        self.btn_go.configure(text="Verify code")
        self.code_box.pack(anchor="w", fill="x", before=self.lbl_msg)
        self.say(f"Cync emailed a code to {self.v_email.get().strip()}. Type it here.")
        self.e_code.focus_set()

    def _failed(self, msg):
        self.busy = False
        self.btn_go.state(["!disabled"])
        self.say(msg, error=True)

    def _done(self, cfg, email):
        self.v_pw.set("")
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()
        self.app.signed_in(cfg, email)


class App:
    def __init__(self, root: tk.Tk, demo: bool = False, store: Store | None = None, mesh_factory=None,
                 cloud_mod=cloud, check_updates: bool = True):
        self.root = root
        self.store = store or Store()
        self.cloud = cloud_mod
        self.settings = self.store.load_settings()
        self.config = self.store.load_config()
        self.mesh_factory = mesh_factory or meshmod.BleMesh
        self.demo = demo
        self.rows: dict[int, LightRow] = {}
        self.dragging: set = set()
        self._pending: dict = {}
        self._calls: queue.Queue = queue.Queue()
        self._closing = False
        self._updating = False
        self._update_manifest = None
        root.title(APP_NAME)
        root.geometry(self.settings.get("geometry", "980x700"))
        root.minsize(760, 480)
        apply_style(root)
        self._build_shell()
        self.mesh = None
        self._start_mesh()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._pump_id = root.after(100, self._pump)
        if check_updates:
            root.after(1500, self.check_updates)

    # ================================================================== frame
    def _build_shell(self):
        r = self.root
        bar = tk.Frame(r, bg=UI["header"], height=52)
        bar.pack(fill="x")
        bar.pack_propagate(False)
        tk.Label(bar, text="💡  " + APP_NAME, bg=UI["header"], fg=UI["header_ink"],
                 font=(FONT, 14, "bold")).pack(side="left", padx=(16, 8))
        self.lbl_version = tk.Label(bar, text=f"v{VERSION}  ·  C by GE / Cync Bluetooth lights", bg=UI["header"],
                                    fg=UI["header_muted"], font=(FONT, 9), cursor="hand2")
        self.lbl_version.pack(side="left", pady=(4, 0))
        self.lbl_version.bind("<Button-1>", lambda _e: self.check_updates(manual=True))
        self.lbl_pill = tk.Label(bar, text="", font=(FONT, 9, "bold"), padx=12, pady=4)
        self.lbl_pill.pack(side="right", padx=16)
        self._header = bar
        self.update_bar = tk.Frame(r, bg=UI["accent_soft"])
        self.lbl_update = tk.Label(self.update_bar, text="", bg=UI["accent_soft"], fg=UI["ink"], font=(FONT, 10),
                                   anchor="w")
        self.lbl_update.pack(side="left", fill="x", expand=True, padx=16, pady=6)
        ttk.Button(self.update_bar, text="Later", command=self.update_bar.pack_forget).pack(
            side="right", padx=(4, 16), pady=4)
        self.btn_update = ttk.Button(self.update_bar, text="Update now", style="Accent.TButton",
                                     command=self.install_update)
        self.btn_update.pack(side="right", pady=4)

        self.statusbar = ttk.Label(r, text="", style="Status.TLabel", anchor="w", padding=(16, 4))
        self.statusbar.pack(side="bottom", fill="x")
        holder = ttk.Frame(r, style="Page.TFrame")
        holder.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(holder, bg=UI["page"], highlightthickness=0)
        sb = ttk.Scrollbar(holder, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = ttk.Frame(self.canvas, style="Page.TFrame", padding=(0, 14, 0, 4))
        self._body_win = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
        self.body.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._body_win, width=e.width))
        r.bind_all("<MouseWheel>", self._wheel)

    def _wheel(self, e):
        try:
            w = self.root.winfo_containing(e.x_root, e.y_root)
        except (tk.TclError, KeyError):
            return
        if w is None or not str(w).startswith(str(self.canvas)):
            return
        if self.body.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(int(-e.delta / 120), "units")

    def later(self, fn):
        """Run fn on the Tk thread soon (safe to call from worker threads: _pump runs it)."""
        if not self._closing:
            self._calls.put(fn)

    def say(self, text: str):
        self.statusbar.configure(text=text)

    def set_pill(self, key: str, detail: str = ""):
        text, bg, fg = meshmod.STATE_TEXT.get(key, (key, UI["header_muted"], "#000000"))
        if key == "connected" and detail:
            text += f" · via {detail}"
        elif key == "connecting" and detail:
            text = f"Connecting to {detail}…"
        self.lbl_pill.configure(text=text, bg=bg, fg=fg)

    # ================================================================== mesh
    def _home(self) -> dict | None:
        if not self.config:
            return None
        homes = self.config.get("homes", [])
        want = self.settings.get("home")
        for h in homes:
            if h.get("id") == want:
                return h
        return homes[0] if homes else None

    def _start_mesh(self):
        if self.mesh is not None:
            self.mesh.stop()
        if self.demo:
            self.mesh = meshmod.DemoMesh()
            self.mesh.start()
        else:
            self.mesh = self.mesh_factory()
            self.mesh.start()
            self.mesh.load_home(self._home())
        self.set_pill(self.mesh.state if not self.demo else "simulated")
        self._rebuild()

    def _pump(self):
        while True:
            try:
                fn = self._calls.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                log.exception("deferred call")
        try:
            changed_lights, rebuild = set(), False
            for _ in range(200):
                try:
                    ev = self.mesh.events.get_nowait()
                except Exception:
                    break
                kind = ev[0]
                if kind == "state":
                    self.set_pill(ev[1], ev[2])
                    self._state_message(ev[1], ev[2])
                    changed_lights.update(self.rows)
                elif kind == "light":
                    changed_lights.add(ev[1])
                elif kind == "lights":
                    rebuild = True
                elif kind == "log":
                    self.say(ev[1])
            if rebuild:
                self._rebuild()
            else:
                for i in changed_lights:
                    row, lt = self.rows.get(i), self.mesh.lights.get(i)
                    if row and lt:
                        row.update(lt)
                if changed_lights:
                    self._update_summary()
        except Exception:
            log.exception("pump")
        if not self._closing:
            self._pump_id = self.root.after(100, self._pump)

    def _state_message(self, key, detail):
        msgs = {
            "searching": "Looking for your lights over Bluetooth…",
            "connected": "Connected. Every light in the home is reachable through this one connection.",
            "not_found": "No light answered. Make sure the lights are powered (wall switch on) and within about "
                         "10 m of this laptop, and close the Cync app on your phone (only one device can "
                         "connect at a time). Still trying…",
            "refused": "The lights did not accept the key from your Cync account. If you reset or re-added the "
                       "lights in the Cync app, sign in again (bottom of the window) to download the new key.",
            "bt_off": "Bluetooth looks off or busy. Turn it on in Windows Settings › Bluetooth & devices. "
                      f"({detail})" if detail else "Bluetooth looks off or busy.",
        }
        if key in msgs:
            self.say(msgs[key])

    def debounce(self, key, fn):
        """Send slider changes at most every SEND_DELAY_MS while dragging; the last value always goes."""
        if key in self._pending:
            self._pending[key] = fn
            return
        self._pending[key] = fn

        def fire():
            f = self._pending.pop(key, None)
            if f:
                f()
        self.root.after(SEND_DELAY_MS, fire)
        for row in self.rows.values():
            if row.lbl_bright is not None:
                row.lbl_bright.configure(text=f"{round(row.v_bright.get())} %")

    # ================================================================== views
    def _clear_body(self):
        for w in self.body.winfo_children():
            w.destroy()
        self.rows = {}
        self.dragging.clear()

    def _rebuild(self):
        self._clear_body()
        if not self.mesh.home:
            self._build_welcome()
        else:
            self._build_lights()
        self.canvas.yview_moveto(0)

    def _build_welcome(self):
        c = card(self.body, "Control your lights from this laptop")
        ttk.Label(c, text="Your lamps are C by GE (Cync) Bluetooth bulbs. This app talks to them directly over the "
                          "laptop's Bluetooth: no hub, no Alexa, no internet once it is set up.",
                  wraplength=640, justify="left", style="Sub.TLabel").pack(anchor="w")
        steps = ttk.Frame(c)
        steps.pack(anchor="w", pady=(10, 12))
        for i, t in enumerate(["Sign in once with your Cync / C by GE account (the one in the phone app).",
                               "The app downloads your light names and your home's Bluetooth key. Your password "
                               "is not saved.",
                               "Keep the lamps powered and within Bluetooth range (about 10 m). The app connects "
                               "by itself."], 1):
            ttk.Label(steps, text=f"{i}.  {t}", wraplength=620, justify="left").pack(anchor="w", pady=1)
        b = ttk.Frame(c)
        b.pack(anchor="w")
        ttk.Button(b, text="Sign in to Cync…", style="Accent.TButton", command=self.open_sign_in).pack(side="left")
        ttk.Button(b, text="Try the demo (simulated lights)", command=self.enter_demo).pack(side="left", padx=10)

        a = card(self.body, "Why Alexa shows these lights as Offline")
        ttk.Label(a, text="Alexa reaches Cync lights through the Cync cloud, and Bluetooth-only bulbs only get to "
                          "the cloud through a Wi-Fi Cync device (a C-Reach bridge, a Cync Wi-Fi plug or switch, "
                          "or a Wi-Fi bulb) in the same home. None is online right now, so Alexa lists your 7 "
                          "lamps but can't reach them. This app does not need that bridge.",
                  wraplength=640, justify="left", style="Sub.TLabel").pack(anchor="w")

    def _build_lights(self):
        m = self.mesh
        home = m.home
        lights = list(m.lights.values())

        def head_right(h):
            homes = (self.config or {}).get("homes", []) if not m.simulated else []
            if len(homes) > 1:
                names = [x["name"] for x in homes]
                v = tk.StringVar(value=home.get("name"))
                cb = ttk.Combobox(h, textvariable=v, values=names, state="readonly", width=22)
                cb.pack(side="right")
                cb.bind("<<ComboboxSelected>>", lambda _e: self.choose_home(names.index(v.get())))
            elif m.simulated:
                ttk.Button(h, text="Leave the demo", style="Link.TButton", command=self.leave_demo).pack(
                    side="right")
        allc = card(self.body, f"All lights · {home.get('name', 'Home')}", right=head_right)
        row = ttk.Frame(allc)
        row.pack(fill="x")
        ttk.Button(row, text="All on", style="Accent.TButton",
                   command=lambda: m.set_power(telink.BROADCAST, True)).pack(side="left")
        ttk.Button(row, text="All off", command=lambda: m.set_power(telink.BROADCAST, False)).pack(
            side="left", padx=(8, 18))
        ttk.Label(row, text="☀", style="Hint.TLabel").pack(side="left")
        self.v_all_b = tk.DoubleVar(value=100)
        sb = ttk.Scale(row, from_=1, to=100, variable=self.v_all_b, length=180,
                       command=lambda _v: self.debounce(("b", "all"), lambda: m.set_brightness(
                           telink.BROADCAST, round(self.v_all_b.get()))))
        sb.pack(side="left", padx=(2, 16))
        self.s_all_b = sb
        if any(lt.caps.get("temp") for lt in lights):
            self.v_all_t = tk.DoubleVar(value=50)
            ttk.Label(row, text="Warm", style="Hint.TLabel").pack(side="left")
            st = ttk.Scale(row, from_=0, to=100, variable=self.v_all_t, length=130,
                           command=lambda _v: self.debounce(("t", "all"), lambda: m.set_temp(
                               telink.BROADCAST, round(self.v_all_t.get()))))
            st.pack(side="left", padx=4)
            ttk.Label(row, text="Cool", style="Hint.TLabel").pack(side="left")
        for s in (sb,):
            s.bind("<ButtonPress-1>", lambda _e, s=s: self.dragging.add(s))
            s.bind("<ButtonRelease-1>", lambda _e, s=s: self.dragging.discard(s))
        self.lbl_summary = ttk.Label(allc, text="", style="Hint.TLabel")
        self.lbl_summary.pack(anchor="w", pady=(8, 0))
        ttk.Separator(allc).pack(fill="x", pady=10)
        scenes = ttk.Frame(allc)
        scenes.pack(fill="x")
        ttk.Label(scenes, text="Scenes", style="Name.TLabel").pack(side="left", padx=(0, 10))
        self.scene_box = scenes
        self._fill_scenes()

        groups: dict[str, list] = {}
        for lt in sorted(lights, key=lambda x: x.name.lower()):
            groups.setdefault(lt.room or ("Lights" if not m.simulated else "Other"), []).append(lt)
        for room, members in sorted(groups.items(), key=lambda kv: (kv[0] in ("Lights", "Other"), kv[0])):
            ids = [lt.id for lt in members]

            def room_right(h, ids=ids):
                ttk.Button(h, text="All off", style="Link.TButton", width=7,
                           command=lambda: [m.set_power(i, False) for i in ids]).pack(side="right")
                ttk.Button(h, text="All on", style="Link.TButton", width=7,
                           command=lambda: [m.set_power(i, True) for i in ids]).pack(side="right", padx=4)
            c = card(self.body, room if len(groups) > 1 or room not in ("Lights", "Other") else "Your lights",
                     right=room_right)
            for lt in members:
                self.rows[lt.id] = LightRow(self, c, lt)

        foot = ttk.Frame(self.body, style="Page.TFrame")
        foot.pack(fill="x", padx=16, pady=(0, 8))
        if m.simulated:
            ttk.Label(foot, text="SIMULATED: these are pretend lights for trying the app.",
                      style="PageText.TLabel").pack(side="left")
        else:
            acct = (self.config or {}).get("account") or "your Cync account"
            ttk.Label(foot, text=f"Lights from {acct}.", style="PageText.TLabel").pack(side="left")
            ttk.Button(foot, text="Sign in again (new lights or key)", style="PageLink.TButton",
                       command=self.open_sign_in).pack(side="left", padx=8)
            ttk.Button(foot, text="Forget this account", style="PageLink.TButton",
                       command=self.forget_account).pack(side="left")
        self._update_summary()

    def _fill_scenes(self):
        for w in list(self.scene_box.winfo_children())[1:]:
            w.destroy()
        for sc in self.store.all_scenes():
            f = ttk.Frame(self.scene_box)
            f.pack(side="left", padx=(0, 8))
            b = ttk.Button(f, text=sc["name"], style="Scene.TButton", command=lambda sc=sc: self.apply_scene(sc))
            b.pack(side="left")
            if not sc.get("builtin"):
                ttk.Button(f, text="✕", style="Link.TButton", width=2,
                           command=lambda n=sc["name"]: self.delete_scene(n)).pack(side="left")
        ttk.Button(self.scene_box, text="Save current as a scene…", style="Link.TButton",
                   command=self.save_scene).pack(side="left", padx=(6, 0))

    def _update_summary(self):
        if not getattr(self, "lbl_summary", None) or not self.lbl_summary.winfo_exists():
            return
        lights = list(self.mesh.lights.values())
        on = sum(1 for lt in lights if lt.reachable and lt.on)
        quiet = [lt.name for lt in lights if not lt.reachable]
        text = f"{on} of {len(lights)} on"
        if quiet and (self.mesh.simulated or self.mesh.state == "connected"):
            text += f" · not responding: {', '.join(quiet)}"
        elif not self.mesh.simulated and self.mesh.state != "connected":
            text = "Waiting for the Bluetooth connection…"
        self.lbl_summary.configure(text=text)

    # ================================================================== actions
    def apply_scene(self, sc):
        self.mesh.apply_scene(sc)
        if self.mesh.can_send():
            self.say(f"Scene: {sc['name']}" + (f" ({sc['note']})" if sc.get("note") else ""))

    def save_scene(self):
        if not any(lt.reachable for lt in self.mesh.lights.values()):
            messagebox.showinfo(APP_NAME, "No light has reported its state yet, so there is nothing to save.",
                                parent=self.root)
            return
        name = simpledialog.askstring(APP_NAME, "Name for this scene (saves what every light is doing now):",
                                      parent=self.root)
        if not name or not name.strip():
            return
        name = name.strip()[:30]
        if any(s["name"].lower() == name.lower() and s.get("builtin") for s in self.store.all_scenes()):
            messagebox.showinfo(APP_NAME, f"“{name}” is a built-in scene. Pick another name.", parent=self.root)
            return
        self.store.save_scene(self.mesh.scene_from_current(name))
        self._fill_scenes()
        self.say(f"Saved scene “{name}”.")

    def delete_scene(self, name):
        if messagebox.askyesno(APP_NAME, f"Delete the scene “{name}”?", parent=self.root):
            self.store.delete_scene(name)
            self._fill_scenes()

    def open_sign_in(self):
        SignInDialog(self)

    def signed_in(self, cfg, email):
        self.store.save_config(cfg)
        self.config = cfg
        self.settings["account"] = email
        self.settings["home"] = cfg["homes"][0]["id"]
        self.store.save_settings(self.settings)
        n = sum(len(h["lights"]) for h in cfg["homes"])
        self.say(f"Downloaded {n} light(s) from your Cync account. Connecting over Bluetooth…")
        if self.demo:
            self.demo = False
            self._start_mesh()
        else:
            self.mesh.load_home(self._home())

    def choose_home(self, index):
        homes = self.config.get("homes", [])
        if 0 <= index < len(homes):
            self.settings["home"] = homes[index]["id"]
            self.store.save_settings(self.settings)
            self.mesh.load_home(homes[index])

    def forget_account(self):
        if not messagebox.askyesno(APP_NAME, "Remove the downloaded light list and Bluetooth key from this "
                                             "laptop? Your Cync account and the lights are not changed; you can "
                                             "sign in again any time.", parent=self.root):
            return
        self.store.forget_config()
        self.config = None
        self.mesh.load_home(None)
        self.say("Removed. Sign in again to control the lights.")

    def enter_demo(self):
        self.demo = True
        self._start_mesh()
        self.say("Demo mode: SIMULATED lights. Nothing is sent over Bluetooth.")

    def leave_demo(self):
        self.demo = False
        self._start_mesh()
        self.say("")

    # ================================================================== updates
    def check_updates(self, manual: bool = False):
        if self._updating or self._closing:
            return
        if updater.is_dev_copy():
            if manual:
                self.say("This is the development copy: it doesn't update itself "
                         "(publish updates from it with tools/publish.py).")
            return
        if manual:
            self.say("Checking for updates…")

        def work():
            try:
                result, error = updater.check(), None
            except Exception as exc:
                result, error = None, f"{type(exc).__name__}: {exc}"
            self.later(lambda: self._update_checked(result, error, manual))
        threading.Thread(target=work, daemon=True).start()

    def _update_checked(self, manifest, error, manual):
        if manifest:
            self._update_manifest = manifest
            notes = (manifest.get("notes") or "").strip()
            self.lbl_update.configure(text=f"Version {manifest['version']} is available (you have {VERSION})."
                                           + (f"   What's new: {notes}" if notes else ""))
            self.btn_update.state(["!disabled"])
            self.update_bar.pack(side="top", fill="x", after=self._header)
        elif manual:
            self.say(f"Could not check for updates: {error}" if error
                     else f"You have the latest version ({VERSION}).")

    def install_update(self):
        m = self._update_manifest
        if not m or self._updating:
            return
        if not messagebox.askyesno(APP_NAME, f"Update from {VERSION} to {m['version']}?\n\nThe new version is "
                                             "downloaded and checked, then the app restarts. Your lights, scenes "
                                             "and settings are kept.", parent=self.root):
            return
        self._updating = True
        self.btn_update.state(["disabled"])

        def say(text):
            self.later(lambda: self.lbl_update.configure(text=text))

        def work():
            try:
                changed = updater.apply(m, progress=say)
                if "requirements.txt" in changed:
                    say("Installing updated Python packages (this can take a minute)…")
                    ok, out = updater.install_requirements()
                    if not ok:
                        raise updater.UpdateError("installing the Python packages failed:\n" + out[-600:])
                self.later(lambda: self._update_done(m, changed, None))
            except Exception as exc:
                self.later(lambda e=exc: self._update_done(m, None, e))
        threading.Thread(target=work, daemon=True).start()

    def _update_done(self, manifest, changed, error):
        self._updating = False
        if error is not None:
            self.lbl_update.configure(text=f"Update failed: {error}")
            self.btn_update.state(["!disabled"])
            messagebox.showerror(APP_NAME, f"The update did not install:\n\n{error}", parent=self.root)
            return
        messagebox.showinfo(APP_NAME, f"Updated to version {manifest['version']} ({len(changed)} file(s) "
                                      "changed). The app will now restart.", parent=self.root)
        updater.restart(sys.argv[1:])
        self.on_close()

    # ================================================================== close
    def on_close(self):
        if self._closing:
            return
        self._closing = True
        try:
            self.settings["geometry"] = self.root.geometry()
            self.store.save_settings(self.settings)
        except Exception:
            pass
        try:
            self.root.after_cancel(self._pump_id)
        except (tk.TclError, ValueError):
            pass
        try:
            self.mesh.stop()
        except Exception:
            pass
        self.root.destroy()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--demo", action="store_true", help="SIMULATED lights (no Bluetooth, no account)")
    args = ap.parse_args(argv)
    store = Store()
    logging.basicConfig(filename=str(store.data_dir / "homelights.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = tk.Tk()
    try:
        root.iconbitmap(os.path.join(HERE, "homelights.ico"))
    except tk.TclError:
        pass
    App(root, demo=args.demo, store=store)
    root.mainloop()


if __name__ == "__main__":
    main()
