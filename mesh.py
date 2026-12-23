"""Talking to the lights.

BleMesh   real Bluetooth: finds a C by GE bulb nearby, logs in to the home's mesh through it, and from
          then on every light in the home is reachable through that one connection (the bulbs relay).
DemoMesh  simulated lights for the demo mode (labelled SIMULATED in the app).

Both run on a background thread. The GUI calls set_power/set_brightness/... from its own thread and
reads what happened from `events` (a queue): ("state", key, detail), ("lights",), ("light", id), ("log", text).
"""
from __future__ import annotations

import asyncio
import logging
import queue
import random
import threading
import time
from dataclasses import dataclass, field

import telink

log = logging.getLogger("homelights.mesh")

STATE_TEXT = {   # key -> (pill text, background, text colour); colours always come with words
    "signed_out": ("Sign in to find your lights", "#3a3a37", "#d8d7d0"),
    "searching": ("Looking for your lights…", "#fab219", "#0b0b0b"),
    "connecting": ("Connecting…", "#fab219", "#0b0b0b"),
    "connected": ("Connected", "#0ca30c", "#ffffff"),
    "not_found": ("No lights in Bluetooth range", "#d03b3b", "#ffffff"),
    "refused": ("Lights refused the mesh key", "#d03b3b", "#ffffff"),
    "bt_off": ("Bluetooth is off or busy", "#d03b3b", "#ffffff"),
    "simulated": ("SIMULATED lights · demo mode", "#6250d6", "#ffffff"),
}

STALE_AFTER = 90.0      # s without a status report -> "not responding"
REFRESH_EVERY = 30.0    # s between status refreshes while connected


@dataclass
class Light:
    id: int
    name: str
    room: str = ""
    mac: str = ""
    caps: dict = field(default_factory=lambda: {"power": True, "brightness": True, "temp": False, "rgb": False})
    on: bool = False
    brightness: int = 0
    temp: int | None = None
    rgb: tuple | None = None
    rgb_mode: bool = False
    seen: float = 0.0        # time.monotonic() of the last status report (0 = never)

    @property
    def reachable(self) -> bool:
        return self.seen > 0 and time.monotonic() - self.seen < STALE_AFTER

    def snapshot(self) -> dict:
        d = {"on": self.on, "brightness": self.brightness}
        if self.rgb_mode and self.rgb:
            d["rgb"] = list(self.rgb)
        elif self.temp is not None:
            d["temp"] = self.temp
        return d


def lights_from_home(home: dict) -> dict[int, Light]:
    out = {}
    for lt in home.get("lights", []):
        caps = dict({"power": True, "brightness": True, "temp": False, "rgb": False}, **(lt.get("caps") or {}))
        out[int(lt["id"])] = Light(id=int(lt["id"]), name=lt.get("name") or f"Light {lt['id']}",
                                   room=lt.get("room") or "", mac=lt.get("mac") or "", caps=caps)
    return out


class MeshBase:
    simulated = False

    def __init__(self):
        self.events: queue.Queue = queue.Queue()
        self.home: dict | None = None
        self.lights: dict[int, Light] = {}
        self.state = "signed_out"
        self.state_detail = ""

    # ---------------------------------------------------------- reporting
    def _emit(self, *ev):
        self.events.put(ev)

    def _set_state(self, key: str, detail: str = ""):
        if (key, detail) != (self.state, self.state_detail):
            self.state, self.state_detail = key, detail
            self._emit("state", key, detail)

    def _update_from_status(self, rec: dict):
        lt = self.lights.get(rec["id"])
        if lt is None:
            return
        lt.on, lt.brightness, lt.rgb_mode = rec["on"], rec["brightness"], rec["rgb_mode"]
        if rec["rgb_mode"]:
            lt.rgb = rec["rgb"]
        else:
            lt.temp = rec["temp"]
        lt.seen = time.monotonic()
        self._emit("light", lt.id)

    def _optimistic(self, target: int, fn):
        """Show a change right away; the bulbs' own status report confirms or corrects it."""
        for lt in (self.lights.values() if target == telink.BROADCAST else [self.lights.get(target)]):
            if lt is not None:
                fn(lt)
                self._emit("light", lt.id)

    # ---------------------------------------------------------- API used by the GUI
    def can_send(self) -> bool:
        return True

    def _blocked(self) -> bool:
        if self.can_send():
            return False
        self._emit("log", "Not connected to the lights yet, so that change was not sent.")
        return True

    def load_home(self, home: dict | None):
        self.home = home
        self.lights = lights_from_home(home) if home else {}
        self._emit("lights")

    def set_power(self, target: int, on: bool):
        if self._blocked():
            return
        def f(lt):
            lt.on = bool(on)
            if on and lt.brightness == 0:
                lt.brightness = 100
        self._optimistic(target, f)
        self._send(target, *telink.cmd_power(on))

    def set_brightness(self, target: int, level: int):
        if self._blocked():
            return
        level = max(0, min(100, int(level)))
        targets = self.lights.values() if target == telink.BROADCAST else [self.lights.get(target)]
        if level > 0 and any(lt is not None and not lt.on for lt in targets):
            self._send(target, *telink.cmd_power(True))

        def f(lt):
            lt.brightness = level
            lt.on = level > 0
        self._optimistic(target, f)
        self._send(target, *telink.cmd_brightness(level))

    def set_temp(self, target: int, temp: int):
        if self._blocked():
            return
        temp = max(0, min(100, int(temp)))

        def f(lt):
            if lt.caps.get("temp"):
                lt.temp, lt.rgb_mode = temp, False
        self._optimistic(target, f)
        self._send(target, *telink.cmd_temp(temp))

    def set_rgb(self, target: int, rgb):
        if self._blocked():
            return
        r, g, b = (max(0, min(255, int(v))) for v in rgb)

        def f(lt):
            if lt.caps.get("rgb"):
                lt.rgb, lt.rgb_mode = (r, g, b), True
        self._optimistic(target, f)
        self._send(target, *telink.cmd_rgb(r, g, b))

    def apply_scene(self, scene: dict, ids=None):
        """Built-in scenes go to every light at once; saved scenes restore each light."""
        if self._blocked():
            return
        if "lights" in scene:
            for key, st in scene["lights"].items():
                i = int(key)
                if i not in self.lights or (ids is not None and i not in ids):
                    continue
                self._apply_one(i, st)
            return
        if ids is None:
            self._apply_one(telink.BROADCAST, scene)
        else:
            for i in ids:
                self._apply_one(i, scene)

    def _apply_one(self, target: int, st: dict):
        if not st.get("on", True):
            self.set_power(target, False)
            return
        self.set_power(target, True)
        if "brightness" in st:
            self.set_brightness(target, st["brightness"])
        if st.get("rgb"):
            self.set_rgb(target, st["rgb"])
        elif st.get("temp") is not None:
            self.set_temp(target, st["temp"])

    def scene_from_current(self, name: str) -> dict:
        return {"name": name, "lights": {str(i): lt.snapshot() for i, lt in self.lights.items() if lt.reachable}}

    # ---------------------------------------------------------- to implement
    def _send(self, target: int, opcode: int, params):
        raise NotImplementedError

    def start(self):
        pass

    def stop(self):
        pass

    def refresh(self):
        pass


def known_macs(home: dict | None) -> dict[str, str]:
    """Normalized MAC (both byte orders, the cloud is not consistent) -> light name."""
    out = {}
    for lt in (home or {}).get("lights", []):
        try:
            mac = telink.normalize_mac(lt.get("mac", ""))
        except ValueError:
            continue
        out[mac] = lt.get("name", "")
        out[telink.reversed_mac(mac)] = lt.get("name", "")
    return out


def pick_candidates(found: dict, home: dict | None) -> list[tuple]:
    """From BleakScanner.discover(return_adv=True): bulbs worth trying, best first.
    Each item: (device, label, rssi). Known lights first, then other GE/Telink bulbs, by signal."""
    macs = known_macs(home)
    out = []
    for addr, (dev, adv) in found.items():
        try:
            norm = telink.normalize_mac(addr)
        except ValueError:
            continue
        name = adv.local_name or getattr(dev, "name", None) or ""
        is_ge = telink.VENDOR_GE in (adv.manufacturer_data or {}) or name == "C by GE"
        if norm in macs or is_ge:
            label = macs.get(norm) or "a nearby bulb"
            rssi = adv.rssi if adv.rssi is not None else -127
            out.append((dev, label, rssi, norm in macs))
    out.sort(key=lambda t: (not t[3], -t[2]))
    return [(d, label, rssi) for d, label, rssi, _known in out]


class BleMesh(MeshBase):
    def __init__(self, scan_seconds: float = 5.0):
        super().__init__()
        self.scan_seconds = scan_seconds
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._client = None
        self._sk = None
        self._macb = None
        self._seq = random.randrange(1, 0xFFFF)
        self._wake: asyncio.Event | None = None
        self._lost: asyncio.Event | None = None
        self._lock: asyncio.Lock | None = None
        self._ready = threading.Event()

    # ---------------------------------------------------------- thread plumbing
    def start(self):
        if self._thread:
            return
        self._thread = threading.Thread(target=self._run, name="ble-mesh", daemon=True)
        self._thread.start()
        self._ready.wait(5)

    def _run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._wake, self._lost, self._lock = asyncio.Event(), asyncio.Event(), asyncio.Lock()
        self._ready.set()
        try:
            loop.run_until_complete(self._main())
        except Exception:
            log.exception("mesh loop crashed")
        finally:
            loop.close()

    def _call(self, coro_fn, *args):
        if self._loop and not self._loop.is_closed():
            try:
                return asyncio.run_coroutine_threadsafe(coro_fn(*args), self._loop)
            except RuntimeError:
                return None
        return None

    def stop(self):
        self._stopping = True
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._wake.set)
            fut = self._call(self._disconnect)
            if fut:
                try:
                    fut.result(timeout=5)
                except Exception:
                    pass
        if self._thread:
            self._thread.join(timeout=6)

    def load_home(self, home):
        super().load_home(home)
        if self._loop and not self._loop.is_closed():
            self._call(self._disconnect)
            self._loop.call_soon_threadsafe(self._wake.set)

    def refresh(self):
        self._call(self._request_status)

    # ---------------------------------------------------------- connection loop
    async def _sleep(self, seconds):
        try:
            await asyncio.wait_for(self._wake.wait(), seconds)
        except asyncio.TimeoutError:
            pass
        self._wake.clear()

    async def _main(self):
        from bleak import BleakScanner
        while not self._stopping:
            if not self.home:
                self._set_state("signed_out")
                await self._sleep(1.0)
                continue
            self._set_state("searching")
            try:
                found = await BleakScanner.discover(timeout=self.scan_seconds, return_adv=True)
            except Exception as e:      # adapter off / missing / busy
                log.info("scan failed: %r", e)
                self._set_state("bt_off", str(e))
                await self._sleep(5.0)
                continue
            if self._stopping:
                break
            cands = pick_candidates(found, self.home)
            if not cands:
                self._set_state("not_found")
                await self._sleep(3.0)
                continue
            result, label = "fail", ""
            refused = 0
            for dev, label, _rssi in cands[:6]:
                if self._stopping or not self.home:
                    break
                self._set_state("connecting", label)
                result = await self._connect(dev)
                if result == "ok":
                    break
                refused += result == "refused"
            if result != "ok":
                self._set_state("refused" if refused and refused == min(len(cands), 6) else "not_found")
                await self._sleep(4.0)
                continue
            self._set_state("connected", label)
            self._emit("log", f"Connected through {label}.")
            await self._session()
            self._emit("log", "Bluetooth connection lost; reconnecting.")

    async def _connect(self, dev) -> str:
        from bleak import BleakClient
        name, pw = self.home["mesh_name"], self.home["mesh_password"]
        loop = asyncio.get_running_loop()
        self._lost.clear()
        client = BleakClient(dev, timeout=15.0,
                             disconnected_callback=lambda _c: loop.call_soon_threadsafe(self._lost.set))
        try:
            await client.connect()
        except Exception as e:
            log.info("connect %s failed: %r", dev.address, e)
            return "fail"
        try:
            pkt, rand8 = telink.login_request(name, pw)
            await client.write_gatt_char(telink.CHAR_PAIR, pkt, response=True)
            await asyncio.sleep(0.3)
            reply = bytes(await client.read_gatt_char(telink.CHAR_PAIR))
            if not telink.login_accepted(reply):
                log.info("login refused by %s: %s", dev.address, reply.hex())
                await client.disconnect()
                return "refused"
            self._sk = telink.session_key(name, pw, rand8, reply)
            self._macb = telink.mac_bytes(dev.address)
            self._client = client
            await client.start_notify(telink.CHAR_NOTIFY, self._on_notify)
            await asyncio.sleep(0.2)
            await client.write_gatt_char(telink.CHAR_NOTIFY, b"\x01", response=True)
            return "ok"
        except Exception as e:
            log.info("login on %s failed: %r", dev.address, e)
            self._client = None
            try:
                await client.disconnect()
            except Exception:
                pass
            return "fail"

    async def _session(self):
        last = time.monotonic()
        while not self._stopping and self._client is not None and self.home:
            try:
                await asyncio.wait_for(self._lost.wait(), 2.0)
                break
            except asyncio.TimeoutError:
                pass
            if not getattr(self._client, "is_connected", False):
                break
            if time.monotonic() - last > REFRESH_EVERY:
                await self._request_status()
                last = time.monotonic()
            for lt in self.lights.values():          # let the GUI grey out lights that went quiet
                if lt.seen and not lt.reachable:
                    lt.seen = 0.0
                    self._emit("light", lt.id)
        await self._disconnect()

    async def _disconnect(self):
        c, self._client, self._sk = self._client, None, None
        if c is not None:
            try:
                await c.disconnect()
            except Exception:
                pass
        if self._lost:
            self._lost.set()

    async def _request_status(self):
        if self._client is None:
            return
        try:
            async with self._lock:
                await self._client.write_gatt_char(telink.CHAR_NOTIFY, b"\x01", response=True)
        except Exception as e:
            log.info("status request failed: %r", e)
            self._lost.set()

    def _on_notify(self, _sender, data: bytearray):
        if self._sk is None:
            return
        try:
            plain = telink.decrypt_notification(self._sk, self._macb, bytes(data))
            for rec in telink.parse_status(plain):
                self._update_from_status(rec)
        except Exception:
            log.exception("bad notification")

    # ---------------------------------------------------------- commands
    def can_send(self) -> bool:
        return self._client is not None and self._sk is not None

    def _send(self, target: int, opcode: int, params):
        if self._client is None:
            return
        self._call(self._send_async, target, opcode, list(params))

    async def _send_async(self, target, opcode, params):
        if self._client is None or self._sk is None:
            return
        self._seq = (self._seq % 0xFFFF) + 1
        pkt = telink.encrypt_packet(self._sk, self._macb, telink.build_command(self._seq, target, opcode, params))
        try:
            async with self._lock:
                await self._client.write_gatt_char(telink.CHAR_COMMAND, pkt, response=False)
        except Exception as e:
            log.info("write failed (%r); retrying with response", e)
            try:
                async with self._lock:
                    await self._client.write_gatt_char(telink.CHAR_COMMAND, pkt, response=True)
            except Exception:
                self._emit("log", "A command did not go through; reconnecting.")
                self._lost.set()


# ------------------------------------------------------------------------------------------ demo
DEMO_HOME = {
    "id": "demo", "name": "Demo home (SIMULATED)", "mesh_name": "demo", "mesh_password": "demo",
    "lights": [
        {"id": 1, "name": "Desk Lamp", "room": "Bedroom", "caps": {"temp": True}},
        {"id": 2, "name": "Bedside Table Lamp", "room": "Bedroom", "caps": {"temp": True}},
        {"id": 3, "name": "Bedside Table Lamp 2", "room": "Bedroom", "caps": {"temp": True}},
        {"id": 4, "name": "Lamp", "room": "Living room", "caps": {"temp": True, "rgb": True}},
        {"id": 5, "name": "Lamp 2", "room": "Living room", "caps": {"temp": True, "rgb": True}},
        {"id": 6, "name": "Porch", "room": "Outside", "caps": {}},
    ],
    "rooms": [],
}


class DemoMesh(MeshBase):
    """Simulated home: changes apply instantly; 'Porch' never answers (to show that state)."""
    simulated = True

    def __init__(self):
        super().__init__()
        self.sent: list[tuple] = []

    def start(self):
        self.load_home(DEMO_HOME)
        rnd = random.Random(7)
        now = time.monotonic()
        for lt in self.lights.values():
            if lt.name == "Porch":
                continue
            lt.on = rnd.random() < 0.5
            lt.brightness = rnd.choice([30, 60, 100]) if lt.on else 0
            lt.temp = rnd.choice([10, 40, 80])
            lt.seen = now
        self._set_state("simulated", "")
        self._emit("lights")

    def refresh(self):
        now = time.monotonic()
        for lt in self.lights.values():
            if lt.name != "Porch":
                lt.seen = now
                self._emit("light", lt.id)

    def _send(self, target, opcode, params):
        self.sent.append((target, opcode, list(params)))
        porch = [lt for lt in self.lights.values() if lt.name == "Porch"]
        for lt in porch:              # the unreachable light does not really change
            lt.seen = 0.0
        if target != telink.BROADCAST:
            lt = self.lights.get(target)
            if lt is not None and lt.name != "Porch":
                lt.seen = time.monotonic()
        else:
            for lt in self.lights.values():
                if lt.name != "Porch":
                    lt.seen = time.monotonic()
