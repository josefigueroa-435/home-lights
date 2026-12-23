"""GUI smoke tests: the window builds, buttons and sliders send the right commands, sign-in works.
Dialogs are stubbed; no Bluetooth and no network are used."""
import shutil
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

import app as appmod
import cloud
import mesh
import telink
from store import Store

HOME = {"id": "7", "name": "Apartment", "mesh_name": "MESH", "mesh_password": "1",
        "lights": [{"id": 1, "name": "Desk Lamp", "room": "Bedroom", "caps": {"temp": True}},
                   {"id": 2, "name": "Lamp", "room": "", "caps": {"temp": True, "rgb": True}},
                   {"id": 3, "name": "Plug", "room": "", "caps": {"brightness": False, "plug": True}}]}
CFG = {"format": 1, "account": "me@example.com", "homes": [HOME]}


class FakeBle(mesh.MeshBase):
    """Stands in for BleMesh: 'connects' at once and records what would go over the air."""

    def __init__(self):
        super().__init__()
        self.sent = []
        self.connected = True

    def can_send(self):
        return self.connected

    def load_home(self, home):
        super().load_home(home)
        if home:
            self._set_state("connected", "Desk Lamp")
            now = time.monotonic()
            for lt in self.lights.values():
                lt.seen = now
        else:
            self._set_state("signed_out")

    def _send(self, target, opcode, params):
        self.sent.append((target, opcode, list(params)))


class FakeCloud:
    CodeNeeded, CloudError = cloud.CodeNeeded, cloud.CloudError
    homes_to_config = staticmethod(lambda homes, account="": dict(CFG, account=account))

    def __init__(self):
        self.calls = []

    def sign_in(self, email, password, code=None):
        self.calls.append((email, password, code))
        if password != "pw":
            raise cloud.CloudError("Cync refused the sign-in: wrong password")
        if code is None:
            raise cloud.CodeNeeded(email)
        return {"access_token": "T", "user_id": 1}

    def fetch_homes(self, creds):
        return [{}]


class AppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp)
        self.root = tk.Tk()
        self.root.withdraw()
        self.fake = None
        self.patches = [mock.patch.object(appmod.messagebox, "askyesno", return_value=True),
                        mock.patch.object(appmod.messagebox, "showinfo"),
                        mock.patch.object(appmod.messagebox, "showerror")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        try:
            self.app.on_close()
        except Exception:
            pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make(self, demo=False, cloud_mod=None):
        def factory():
            self.fake = FakeBle()
            return self.fake
        self.app = appmod.App(self.root, demo=demo, store=self.store, mesh_factory=factory,
                              cloud_mod=cloud_mod or FakeCloud(), check_updates=False)
        self.spin(0.3)
        return self.app

    def spin(self, seconds=0.2, until=None):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.root.update()
            if until and until():
                return True
            time.sleep(0.01)
        return until() if until else True

    def buttons(self, text):
        out = []

        def walk(w):
            for c in w.winfo_children():
                try:
                    if c.winfo_class() == "TButton" and c.cget("text") == text:
                        out.append(c)
                except tk.TclError:
                    pass
                walk(c)
        walk(self.root)
        return out

    # ------------------------------------------------------------------ tests
    def test_welcome_then_demo(self):
        a = self.make()
        self.assertEqual(a.lbl_pill.cget("text"), mesh.STATE_TEXT["signed_out"][0])
        self.assertTrue(self.buttons("Sign in to Cync…"))
        self.buttons("Try the demo (simulated lights)")[0].invoke()
        self.spin()
        self.assertTrue(a.mesh.simulated)
        self.assertIn("SIMULATED", a.lbl_pill.cget("text"))
        self.assertEqual(len(a.rows), 6)
        porch = [r for r in a.rows.values() if a.mesh.lights[r.id].name == "Porch"][0]
        self.assertEqual(porch.lbl_state.cget("text"), "Not responding")
        self.buttons("Leave the demo")[0].invoke()
        self.spin()
        self.assertFalse(a.mesh.simulated)
        self.assertTrue(self.buttons("Sign in to Cync…"))

    def test_controls_send_commands(self):
        self.store.save_config(CFG)
        a = self.make()
        self.assertIn("Connected", a.lbl_pill.cget("text"))
        self.assertEqual(set(a.rows), {1, 2, 3})
        self.assertIsNone(a.rows[3].lbl_bright)          # the plug has no brightness slider
        self.assertIsNotNone(a.rows[2].swatch)            # colour bulb has a swatch
        self.assertIsNone(a.rows[1].swatch)
        row = a.rows[1]
        row.switch._click()
        self.spin()
        self.assertEqual(self.fake.sent[-1], (1, telink.OP_POWER, [1 if row.switch.value else 0]))
        self.fake.sent.clear()
        for v in (20, 30, 40, 55):                         # a drag: several values, last one must arrive
            row.v_bright.set(v)
            a.debounce(("b", 1), row._send_bright)
        self.spin(0.4)
        bright = [s for s in self.fake.sent if s[1] == telink.OP_BRIGHTNESS]
        self.assertEqual(bright[-1], (1, telink.OP_BRIGHTNESS, [55]))
        self.assertLessEqual(len(bright), 2)
        self.fake.sent.clear()
        self.buttons("All off")[0].invoke()
        self.assertEqual(self.fake.sent, [(telink.BROADCAST, telink.OP_POWER, [0])])
        self.spin()
        self.assertEqual(a.rows[2].lbl_state.cget("text"), "Off")
        self.assertIn("0 of 3 on", a.lbl_summary.cget("text"))
        with mock.patch.object(appmod.colorchooser, "askcolor", return_value=((10, 20, 30), "#0a141e")):
            a.rows[2]._pick_color()
        self.assertEqual(self.fake.sent[-1], (2, telink.OP_COLOR, [telink.COLOR_RGB, 10, 20, 30]))

    def test_scenes(self):
        self.store.save_config(CFG)
        a = self.make()
        self.buttons("Relax")[0].invoke()
        self.assertIn((telink.BROADCAST, telink.OP_BRIGHTNESS, [40]), self.fake.sent)
        with mock.patch.object(appmod.simpledialog, "askstring", return_value="Movie night"):
            a.save_scene()
        self.assertEqual([s["name"] for s in self.store.user_scenes()], ["Movie night"])
        self.spin()
        self.assertTrue(self.buttons("Movie night"))
        self.fake.sent.clear()
        self.buttons("Movie night")[0].invoke()
        self.assertTrue(self.fake.sent and all(s[0] != telink.BROADCAST for s in self.fake.sent))
        with mock.patch.object(appmod.simpledialog, "askstring", return_value="relax"):
            a.save_scene()                                   # built-in name refused
        self.assertEqual(len(self.store.user_scenes()), 1)
        a.delete_scene("Movie night")
        self.assertEqual(self.store.user_scenes(), [])

    def test_not_connected_sends_nothing(self):
        self.store.save_config(CFG)
        a = self.make()
        self.fake.connected = False
        self.fake._set_state("searching")
        self.spin()
        self.fake.sent.clear()
        self.buttons("All on")[0].invoke()
        self.spin()
        self.assertEqual(self.fake.sent, [])
        self.assertIn("Not connected", a.statusbar.cget("text"))
        self.assertEqual(a.rows[1].lbl_state.cget("text"), "Not connected yet")

    def test_sign_in_with_code(self):
        fc = FakeCloud()
        a = self.make(cloud_mod=fc)
        a.open_sign_in()
        self.spin()
        dlg = [w for w in self.root.winfo_children() if isinstance(w, appmod.SignInDialog)][0]
        dlg.v_email.set("me@example.com")
        dlg.v_pw.set("wrong")
        dlg.submit()
        self.assertTrue(self.spin(2, until=lambda: not dlg.busy))
        self.assertIn("wrong password", dlg.lbl_msg.cget("text"))
        dlg.v_pw.set("pw")
        dlg.submit()
        self.assertTrue(self.spin(2, until=lambda: dlg.need_code and not dlg.busy))
        self.assertIn("emailed a code", dlg.lbl_msg.cget("text"))
        dlg.v_code.set("123456")
        dlg.submit()
        self.assertTrue(self.spin(2, until=lambda: a.config is not None))
        self.spin()
        self.assertEqual(fc.calls[-1], ("me@example.com", "pw", "123456"))
        saved = (self.tmp / "lights.json").read_text(encoding="utf-8")
        self.assertNotIn('"pw"', saved)
        self.assertNotIn("pw", self.store.load_settings().values())
        self.assertEqual(set(a.rows), {1, 2, 3})
        self.assertIn("Connected", a.lbl_pill.cget("text"))
        # forget it again
        a.forget_account()
        self.spin()
        self.assertIsNone(self.store.load_config())
        self.assertTrue(self.buttons("Sign in to Cync…"))

    def test_close_saves_geometry(self):
        a = self.make()
        a.on_close()
        self.assertIn("geometry", self.store.load_settings())
        self.root = tk.Tk()           # tearDown's on_close is a no-op now
        self.root.withdraw()


if __name__ == "__main__":
    unittest.main()
