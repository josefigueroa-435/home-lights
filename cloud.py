"""One-time download of the light list and Bluetooth mesh key from the Cync (C by GE) account.

The bulbs only accept commands from someone who knows their home's mesh name and key. Those live in
the Cync account, so the app signs in ONCE (email, password, and the code Cync emails), downloads
them, and from then on talks to the bulbs over Bluetooth with no internet.

Nothing here stores the password or the sign-in token: only homes_to_config()'s result is saved.

Endpoints and the mesh-key mapping (mesh name = home "mac", password = home "access_key") as used by
nikshriv/cync_lights, juanboro/cync2mqtt and google/python-laurel.
"""
from __future__ import annotations

import random
import string

import requests

API = "https://api.gelighting.com/v2"
CORP_ID = "1007d2ad150c4000"
TIMEOUT = 15

# deviceType -> what the light can do (table from nikshriv/cync_lights, cync_hub.py)
CAPS = {
    "power": {1, 5, 6, 7, 8, 9, 10, 11, 13, 14, 15, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31,
              32, 33, 34, 35, 36, 37, 38, 39, 40, 48, 49, 51, 52, 53, 54, 55, 56, 57, 58, 59, 61, 62, 63, 64, 65,
              66, 67, 68, 80, 81, 82, 83, 85, *range(128, 155), 156, *range(158, 166)},
    "brightness": {1, 5, 6, 7, 8, 9, 10, 11, 13, 14, 15, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30,
                   31, 32, 33, 34, 35, 36, 37, 48, 49, 55, 56, 80, 81, 82, 83, 85, *range(128, 155), 156,
                   *range(158, 166)},
    "temp": {5, 6, 7, 8, 10, 11, 14, 15, 19, 20, 21, 22, 23, 25, 26, 28, 29, 30, 31, 32, 33, 34, 35, 80, 82, 83,
             85, *range(129, 134), *range(135, 148), 153, 154, 156, *range(158, 166)},
    "rgb": {6, 7, 8, 21, 22, 23, 30, 31, 32, 33, 34, 35, 131, 132, 133, *range(137, 144), 146, 147, 153, 154,
            156, *range(158, 166)},
    "plug": {64, 65, 66, 67, 68},
}


class CloudError(Exception):
    """Sign-in or download failed; str() is a message for the user."""


class CodeNeeded(Exception):
    """Cync emailed a one-time code; call sign_in again with code=..."""


def _resource() -> str:
    return "".join(random.choice(string.ascii_lowercase) for _ in range(16))


def _err(resp) -> str:
    try:
        e = resp.json().get("error", {})
        return str(e.get("msg") or e) or f"HTTP {resp.status_code}"
    except ValueError:
        return f"HTTP {resp.status_code}"


def sign_in(email: str, password: str, code: str | None = None, http=requests) -> dict:
    """Returns {"access_token", "user_id", ...}. Raises CodeNeeded (code sent) or CloudError."""
    email = email.strip()
    if not email or not password:
        raise CloudError("Enter the email and password of your Cync / C by GE account.")
    try:
        if code:
            r = http.post(f"{API}/user_auth/two_factor", timeout=TIMEOUT,
                          json={"corp_id": CORP_ID, "email": email, "password": password,
                                "two_factor": code.strip(), "resource": _resource()})
        else:
            r = http.post(f"{API}/user_auth", timeout=TIMEOUT,
                          json={"corp_id": CORP_ID, "email": email, "password": password})
    except requests.RequestException as e:
        raise CloudError(f"Could not reach the Cync service ({e.__class__.__name__}). Check the internet.")
    if r.status_code == 200:
        data = r.json()
        if data.get("access_token") and data.get("user_id") is not None:
            return data
        raise CloudError("Cync answered without a sign-in token.")
    if code:
        raise CloudError(f"Cync did not accept that code: {_err(r)}")
    if r.status_code == 400:
        # Cync accounts now need an emailed code (the same as the phone app asks for).
        try:
            rc = http.post(f"{API}/two_factor/email/verifycode", timeout=TIMEOUT,
                           json={"corp_id": CORP_ID, "email": email, "local_lang": "en-us"})
        except requests.RequestException as e:
            raise CloudError(f"Could not reach the Cync service ({e.__class__.__name__}).")
        if rc.status_code == 200:
            raise CodeNeeded(email)
        raise CloudError(f"Cync refused the sign-in: {_err(r)}")
    raise CloudError(f"Cync refused the sign-in: {_err(r)}")


def fetch_homes(creds: dict, http=requests) -> list[dict]:
    """The account's homes, each with its 'properties' (bulbsArray, groupsArray)."""
    h = {"Access-Token": creds["access_token"]}
    try:
        r = http.get(f"{API}/user/{creds['user_id']}/subscribe/devices", headers=h, timeout=TIMEOUT)
        homes = r.json()
        if not isinstance(homes, list):
            raise CloudError(f"Could not list your homes: {_err(r)}")
        for home in homes:
            rp = http.get(f"{API}/product/{home['product_id']}/device/{home['id']}/property", headers=h,
                          timeout=TIMEOUT)
            home["properties"] = rp.json() if rp.status_code == 200 else {}
    except requests.RequestException as e:
        raise CloudError(f"Could not download your lights ({e.__class__.__name__}).")
    return homes


def mesh_id(device_id, home_id) -> int:
    """Bluetooth mesh address of a light from its cloud deviceID (cync_lights' formula)."""
    d, h = int(device_id), int(home_id or 0)
    if h and d > h:                       # deviceID = home id followed by the light's number
        rem = d % h
        mid = (rem % 1000) + (rem // 1000) * 256
        if 0 < mid < 0xFFFF:
            return mid
    return int(str(d)[-3:])               # cync2mqtt's rule: the last three digits


def caps_for(device_type) -> dict:
    try:
        t = int(device_type)
    except (TypeError, ValueError):
        t = -1
    known = any(t in s for s in CAPS.values())
    return {"power": t in CAPS["power"] or not known,
            "brightness": t in CAPS["brightness"] or not known,
            "temp": t in CAPS["temp"],
            "rgb": t in CAPS["rgb"],
            "plug": t in CAPS["plug"]}


def homes_to_config(homes: list[dict], account: str = "") -> dict:
    """What the app keeps: per home the mesh name/key and its lights and rooms. No password, no token."""
    out = []
    for home in homes:
        props = home.get("properties") or {}
        bulbs = props.get("bulbsArray") or []
        if not bulbs or not home.get("mac") or home.get("access_key") in (None, ""):
            continue
        hid = home.get("id", 0)
        lights = []
        for b in bulbs:
            if "deviceID" not in b:
                continue
            mid = mesh_id(b["deviceID"], hid)
            mac = str(b.get("mac") or "")
            lights.append({"id": mid, "name": str(b.get("displayName") or f"Light {mid}"), "mac": mac,
                           "type": b.get("deviceType"), "caps": caps_for(b.get("deviceType")), "room": ""})
        by_id = {lt["id"]: lt for lt in lights}
        rooms = []
        for g in props.get("groupsArray") or []:
            ids = []
            for raw in g.get("deviceIDArray") or []:
                try:
                    i = (int(raw) % 1000) + (int(raw) // 1000) * 256
                except (TypeError, ValueError):
                    continue
                if i in by_id:
                    ids.append(i)
            if not ids or g.get("isSubgroup"):
                continue
            name = str(g.get("displayName") or "Room")
            rooms.append({"id": g.get("groupID"), "name": name, "lights": ids})
            for i in ids:
                by_id[i]["room"] = by_id[i]["room"] or name
        out.append({"id": str(hid), "name": str(home.get("name") or "Home"), "mesh_name": str(home["mac"]),
                    "mesh_password": str(home["access_key"]), "lights": sorted(lights, key=lambda x: x["id"]),
                    "rooms": rooms})
    if not out:
        raise CloudError("Your Cync account has no Bluetooth lights in it.")
    return {"format": 1, "account": account, "homes": out}
