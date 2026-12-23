"""Light state, commands, scenes and bulb discovery, without Bluetooth."""
import time
import unittest
from types import SimpleNamespace

import mesh
import telink

HOME = {"id": "1", "name": "Home", "mesh_name": "MESH", "mesh_password": "1234",
        "lights": [{"id": 1, "name": "Desk Lamp", "mac": "341343659DAD", "caps": {"temp": True}},
                   {"id": 2, "name": "Lamp", "mac": "AD:9D:65:43:13:35", "caps": {"rgb": True, "temp": True}}]}


def drain(m):
    out = []
    while not m.events.empty():
        out.append(m.events.get_nowait())
    return out


class Demo(unittest.TestCase):
    def setUp(self):
        self.m = mesh.DemoMesh()
        self.m.start()

    def test_starts_simulated(self):
        ev = drain(self.m)
        self.assertIn(("state", "simulated", ""), ev)
        self.assertTrue(self.m.simulated)
        porch = [lt for lt in self.m.lights.values() if lt.name == "Porch"][0]
        self.assertFalse(porch.reachable)
        self.assertTrue(all(lt.reachable for lt in self.m.lights.values() if lt.name != "Porch"))

    def test_commands(self):
        drain(self.m)
        self.m.set_power(1, True)
        self.m.set_brightness(1, 30)
        self.m.set_temp(1, 80)
        lt = self.m.lights[1]
        self.assertEqual((lt.on, lt.brightness, lt.temp), (True, 30, 80))
        self.assertEqual(self.m.sent[-3:], [(1, telink.OP_POWER, [1]), (1, telink.OP_BRIGHTNESS, [30]),
                                            (1, telink.OP_COLOR, [telink.COLOR_TEMP, 80])])
        self.m.set_brightness(1, 0)
        self.assertFalse(lt.on)
        self.m.set_rgb(4, (255, 0, 0))
        self.assertTrue(self.m.lights[4].rgb_mode)
        self.m.set_rgb(1, (255, 0, 0))      # light 1 has no colour: state not faked
        self.assertFalse(self.m.lights[1].rgb_mode)
        self.assertIn(("light", 1), drain(self.m))

    def test_brightness_turns_light_on_first(self):
        self.m.set_power(2, False)
        self.m.sent.clear()
        self.m.set_brightness(2, 50)
        self.assertEqual([c[1] for c in self.m.sent], [telink.OP_POWER, telink.OP_BRIGHTNESS])

    def test_broadcast_and_scenes(self):
        self.m.set_power(telink.BROADCAST, False)
        self.assertTrue(all(not lt.on for lt in self.m.lights.values()))
        self.m.sent.clear()
        self.m.apply_scene({"name": "Relax", "on": True, "brightness": 40, "temp": 10})
        self.assertTrue(all(c[0] == telink.BROADCAST for c in self.m.sent))
        self.assertEqual(self.m.lights[2].brightness, 40)
        saved = self.m.scene_from_current("Mine")
        self.assertNotIn("6", saved["lights"])           # the unreachable porch is not saved
        self.m.set_power(telink.BROADCAST, False)
        self.m.sent.clear()
        self.m.apply_scene(saved)
        self.assertTrue(all(c[0] != telink.BROADCAST for c in self.m.sent))
        self.assertTrue(self.m.lights[2].on)
        self.assertEqual(self.m.lights[2].temp, 10)
        self.m.apply_scene({"name": "Off", "on": False})
        self.assertFalse(self.m.lights[2].on)


class Real(unittest.TestCase):
    def test_blocked_until_connected(self):
        m = mesh.BleMesh()
        m.load_home(HOME)
        drain(m)
        m.set_power(1, True)
        self.assertFalse(m.lights[1].on)          # not faked while not connected
        self.assertEqual(drain(m)[0][0], "log")

    def test_status_notification_updates_lights(self):
        m = mesh.BleMesh()
        m.load_home(HOME)
        m._sk = bytes(range(16))
        m._macb = telink.mac_bytes("34:13:43:65:9D:AD")
        plain = bytearray(20)
        plain[:7] = bytes([1, 2, 3, 4, 5, 0, 0])
        plain[7] = telink.OP_STATUS
        plain[10:14] = bytes([1, 1, 64, 25])
        plain[14:18] = bytes([2, 1, 128 + 90, 0xE0])
        wire = telink.decrypt_notification(m._sk, m._macb, bytes(plain))     # the cipher is its own inverse
        m._on_notify(None, bytearray(wire))
        a, b = m.lights[1], m.lights[2]
        self.assertEqual((a.on, a.brightness, a.temp, a.rgb_mode), (True, 64, 25, False))
        self.assertEqual((b.brightness, b.rgb), (90, (255, 0, 0)))
        self.assertTrue(a.reachable and b.reachable)
        self.assertEqual(a.snapshot(), {"on": True, "brightness": 64, "temp": 25})
        self.assertEqual(b.snapshot(), {"on": True, "brightness": 90, "rgb": [255, 0, 0]})
        m._on_notify(None, bytearray(b"\x00" * 5))          # junk is ignored

    def test_stale_light(self):
        lt = mesh.Light(id=1, name="x", seen=time.monotonic() - mesh.STALE_AFTER - 1)
        self.assertFalse(lt.reachable)

    def test_pick_candidates(self):
        def dev(addr, rssi, name=None, mfr=None):
            return addr, (SimpleNamespace(address=addr, name=name),
                          SimpleNamespace(local_name=name, rssi=rssi, manufacturer_data=mfr or {}))
        found = dict([dev("34:13:43:65:9D:AD", -80, mfr={0x0211: b"x"}),              # known (desk lamp)
                      dev("35:13:43:65:9D:AD", -70, mfr={0x0211: b"x"}),              # known, reversed MAC
                      dev("34:13:43:11:22:33", -50, name="C by GE"),                  # unknown GE bulb
                      dev("AA:BB:CC:DD:EE:FF", -40, name="Sonos"),                    # not a bulb
                      dev("not-a-mac", -30)])
        c = mesh.pick_candidates(found, HOME)
        self.assertEqual([d.address for d, _l, _r in c],
                         ["35:13:43:65:9D:AD", "34:13:43:65:9D:AD", "34:13:43:11:22:33"])
        self.assertEqual(c[0][1], "Lamp")
        self.assertEqual(c[2][1], "a nearby bulb")


if __name__ == "__main__":
    unittest.main()
