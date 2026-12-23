"""Cync sign-in flow (with a fake web service), the saved light list, and scenes."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import cloud
from store import Store


class FakeResp:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def json(self):
        if isinstance(self._data, Exception):
            raise self._data
        return self._data


class FakeHttp:
    """Behaves like the Cync API: password then emailed code, then homes and their lights."""

    def __init__(self, needs_code=True, good_code="123456"):
        self.needs_code, self.good_code = needs_code, good_code
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append(("POST", url, json))
        if url.endswith("/user_auth"):
            if json["password"] != "pw":
                return FakeResp(400, {"error": {"msg": "password error"}})
            if self.needs_code:
                return FakeResp(400, {"error": {"msg": "two factor"}})
            return FakeResp(200, {"access_token": "TOKEN", "user_id": 42, "refresh_token": "R"})
        if url.endswith("/two_factor/email/verifycode"):
            return FakeResp(200 if json["email"] == "me@example.com" else 400, {})
        if url.endswith("/user_auth/two_factor"):
            if json["two_factor"] == self.good_code:
                return FakeResp(200, {"access_token": "TOKEN", "user_id": 42, "refresh_token": "R"})
            return FakeResp(400, {"error": {"msg": "code error"}})
        return FakeResp(404, {})

    def get(self, url, headers=None, timeout=None):
        self.calls.append(("GET", url, headers))
        assert headers == {"Access-Token": "TOKEN"}
        if url.endswith("/user/42/subscribe/devices"):
            return FakeResp(200, [{"id": 1000123, "product_id": "PID", "name": "Apartment", "mac": "MESHNAME01",
                                   "access_key": 987654}])
        if url.endswith("/product/PID/device/1000123/property"):
            return FakeResp(200, {
                "bulbsArray": [
                    {"deviceID": 1000123001, "displayName": "Desk Lamp", "mac": "341343659DAD", "deviceType": 5},
                    {"deviceID": 1000123002, "displayName": "Lamp", "mac": "341343A79FFF", "deviceType": 131},
                    {"deviceID": 1000123003, "displayName": "Plug", "mac": "341343000001", "deviceType": 64},
                ],
                "groupsArray": [{"groupID": 1, "displayName": "Bedroom", "deviceIDArray": [1, 2]},
                                {"groupID": 2, "displayName": "Empty", "deviceIDArray": []}],
            })
        return FakeResp(404, {})


class SignIn(unittest.TestCase):
    def test_code_flow(self):
        http = FakeHttp()
        with self.assertRaises(cloud.CodeNeeded):
            cloud.sign_in("me@example.com", "pw", http=http)
        with self.assertRaises(cloud.CloudError):
            cloud.sign_in("me@example.com", "pw", code="000000", http=http)
        creds = cloud.sign_in("me@example.com", "pw", code=" 123456 ", http=http)
        self.assertEqual(creds["user_id"], 42)
        self.assertEqual(http.calls[-1][2]["two_factor"], "123456")
        self.assertEqual(len(http.calls[-1][2]["resource"]), 16)

    def test_no_code_needed_and_errors(self):
        self.assertEqual(cloud.sign_in("a@b.c", "pw", http=FakeHttp(needs_code=False))["access_token"], "TOKEN")
        with self.assertRaises(cloud.CloudError) as e:
            cloud.sign_in("someone@else.com", "pw", http=FakeHttp())
        self.assertIn("refused", str(e.exception))
        with self.assertRaises(cloud.CloudError):
            cloud.sign_in("", "", http=FakeHttp())

    def test_homes_to_config(self):
        http = FakeHttp(needs_code=False)
        creds = cloud.sign_in("me@example.com", "pw", http=http)
        cfg = cloud.homes_to_config(cloud.fetch_homes(creds, http=http), account="me@example.com")
        home = cfg["homes"][0]
        self.assertEqual(home["mesh_name"], "MESHNAME01")
        self.assertEqual(home["mesh_password"], "987654")
        self.assertEqual([lt["id"] for lt in home["lights"]], [1, 2, 3])
        desk, lamp, plug = home["lights"]
        self.assertTrue(desk["caps"]["temp"])
        self.assertFalse(desk["caps"]["rgb"])
        self.assertTrue(lamp["caps"]["rgb"])
        self.assertTrue(plug["caps"]["plug"])
        self.assertFalse(plug["caps"]["brightness"])
        self.assertEqual(desk["room"], "Bedroom")
        self.assertEqual(plug["room"], "")
        self.assertEqual([r["name"] for r in home["rooms"]], ["Bedroom"])
        text = json.dumps(cfg)
        for secret in ("TOKEN", '"pw"', "refresh_token", "access_token"):
            self.assertNotIn(secret, text)

    def test_mesh_id(self):
        self.assertEqual(cloud.mesh_id(1000123001, 1000123), 1)
        self.assertEqual(cloud.mesh_id(1000123255, 1000123), 255)
        self.assertEqual(cloud.mesh_id(123456789012, 0), 12)        # fallback: last three digits
        self.assertEqual(cloud.mesh_id("1000123007", "1000123"), 7)

    def test_unknown_type_gets_basic_controls(self):
        caps = cloud.caps_for(None)
        self.assertTrue(caps["power"] and caps["brightness"])
        self.assertFalse(caps["temp"] or caps["rgb"])

    def test_empty_account(self):
        with self.assertRaises(cloud.CloudError):
            cloud.homes_to_config([{"id": 1, "mac": "x", "access_key": 1, "properties": {}}])


class Storage(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.s = Store(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_config_roundtrip_and_forget(self):
        self.assertIsNone(self.s.load_config())
        cfg = {"format": 1, "homes": [{"id": "1", "mesh_name": "m", "mesh_password": "1", "lights": []}]}
        self.s.save_config(cfg)
        self.assertEqual(self.s.load_config(), cfg)
        self.s.forget_config()
        self.assertIsNone(self.s.load_config())
        self.s.forget_config()      # twice is fine

    def test_refuses_secrets(self):
        with self.assertRaises(ValueError):
            self.s.save_config({"homes": [{"id": "1", "lights": [], "access_token": "x"}]})
        with self.assertRaises(ValueError):
            self.s.save_config({"password": "x", "homes": [{}]})
        self.assertFalse(self.s.lights_file.exists())

    def test_corrupt_files(self):
        self.s.lights_file.write_text("{not json", encoding="utf-8")
        self.assertIsNone(self.s.load_config())
        (self.tmp / "settings.json").write_text("[1,2]", encoding="utf-8")
        self.assertEqual(self.s.load_settings(), {})

    def test_scenes(self):
        names = [x["name"] for x in self.s.all_scenes()]
        self.assertEqual(names[:4], ["Bright", "Reading", "Relax", "Night light"])
        self.s.save_scene({"name": "Movie", "lights": {"1": {"on": True, "brightness": 20}}})
        self.s.save_scene({"name": "Movie", "lights": {"1": {"on": False}}})     # replaces
        user = self.s.user_scenes()
        self.assertEqual(len(user), 1)
        self.assertEqual(user[0]["lights"]["1"], {"on": False})
        self.s.delete_scene("Movie")
        self.assertEqual(self.s.user_scenes(), [])


if __name__ == "__main__":
    unittest.main()
