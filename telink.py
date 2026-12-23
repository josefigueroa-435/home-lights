"""Telink Bluetooth mesh: the radio protocol inside C by GE / Cync Bluetooth bulbs.

Pure functions only (no Bluetooth here), so everything can be unit-tested.

Ported from google/python-dimond (Apache-2.0, itself based on mjg59/python-tikteck) and checked
against juanboro/cync2mqtt (acync/mesh.py), which drives the same bulbs with bleak:

* Login: write 0x0C + 8 random bytes + 8 bytes proving we know the mesh name/password to the pair
  characteristic, then read it back. 0x0D + 8 bytes from the bulb means "accepted"; the session key
  is made from both random halves. Anything else (0x0E) means wrong mesh name/password.
* Commands: 20-byte packets (sequence, target mesh id, opcode, vendor 0x0211, parameters), signed
  and encrypted with the session key, written to the command characteristic.
* Status: encrypted notifications; opcode 0xDC carries the state of up to two lights.
"""
from __future__ import annotations

import os

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

VENDOR_GE = 0x0211            # Telink vendor id used by C by GE (also its BLE company id)
BROADCAST = 0xFFFF            # target every light on the mesh

SERVICE = "00010203-0405-0607-0809-0a0b0c0d1910"
CHAR_NOTIFY = "00010203-0405-0607-0809-0a0b0c0d1911"
CHAR_COMMAND = "00010203-0405-0607-0809-0a0b0c0d1912"
CHAR_PAIR = "00010203-0405-0607-0809-0a0b0c0d1914"

OP_POWER = 0xD0               # [1 | 0]
OP_BRIGHTNESS = 0xD2          # [0..100]
OP_STATUS_REQUEST = 0xDA      # []
OP_STATUS = 0xDC              # notification: two 4-byte light records
OP_COLOR = 0xE2               # [0x05, temp 0..100] or [0x04, r, g, b]
COLOR_TEMP = 0x05
COLOR_RGB = 0x04

LOGIN_REQUEST = 0x0C
LOGIN_OK = 0x0D
LOGIN_REFUSED = 0x0E


def aes(key: bytes, data: bytes) -> bytes:
    """Telink's AES-128: ECB on byte-reversed key and block, result reversed again."""
    if len(key) != 16 or len(data) != 16:
        raise ValueError("Telink AES works on 16-byte keys and blocks")
    enc = Cipher(algorithms.AES(bytes(reversed(key))), modes.ECB()).encryptor()
    out = enc.update(bytes(reversed(data))) + enc.finalize()
    return bytes(reversed(out))


def _pad16(text: str) -> bytes:
    return str(text).encode("utf-8")[:16].ljust(16, b"\0")


def name_xor_password(name: str, password: str) -> bytes:
    return bytes(a ^ b for a, b in zip(_pad16(name), _pad16(password)))


def login_request(name: str, password: str, rand8: bytes | None = None) -> tuple[bytes, bytes]:
    """The 17-byte packet to write to CHAR_PAIR, and the 8 random bytes it used."""
    rand8 = bytes(rand8) if rand8 is not None else os.urandom(8)
    if len(rand8) != 8:
        raise ValueError("need 8 random bytes")
    proof = aes(rand8 + bytes(8), name_xor_password(name, password))
    return bytes([LOGIN_REQUEST]) + rand8 + proof[:8], rand8


def login_accepted(reply: bytes) -> bool:
    return len(reply) >= 9 and reply[0] == LOGIN_OK


def session_key(name: str, password: str, rand8: bytes, reply: bytes) -> bytes:
    """Session key from our random bytes and the bulb's reply (0x0D + 8 bytes)."""
    return aes(name_xor_password(name, password), bytes(rand8[:8]) + bytes(reply[1:9]))


def mac_bytes(mac: str) -> bytes:
    """'34:13:43:65:9D:AD' -> bytes in the little-endian order the mesh uses (AD 9D 65 43 13 34)."""
    parts = normalize_mac(mac).split(":")
    return bytes(int(p, 16) for p in reversed(parts))


def normalize_mac(mac: str) -> str:
    hexd = "".join(ch for ch in str(mac) if ch.isalnum()).upper()
    if len(hexd) != 12 or any(ch not in "0123456789ABCDEF" for ch in hexd):
        raise ValueError(f"not a MAC address: {mac!r}")
    return ":".join(hexd[i:i + 2] for i in range(0, 12, 2))


def reversed_mac(mac: str) -> str:
    return ":".join(reversed(normalize_mac(mac).split(":")))


def build_command(seq: int, target: int, opcode: int, params=(), vendor: int = VENDOR_GE) -> bytearray:
    """Plain 20-byte command packet (before encryption)."""
    params = list(params)
    if len(params) > 10:
        raise ValueError("at most 10 parameter bytes")
    p = bytearray(20)
    p[0] = seq & 0xFF
    p[1] = (seq >> 8) & 0xFF
    p[5] = target & 0xFF
    p[6] = (target >> 8) & 0xFF
    p[7] = opcode & 0xFF
    p[8] = vendor & 0xFF
    p[9] = (vendor >> 8) & 0xFF
    for i, b in enumerate(params):
        p[10 + i] = int(b) & 0xFF
    return p


def encrypt_packet(sk: bytes, macb: bytes, packet) -> bytes:
    """Sign (2-byte MAC in bytes 3-4) and encrypt bytes 5-19 of a command packet.

    macb is mac_bytes() of the bulb we are connected to."""
    p = bytearray(packet)
    a = macb
    nonce = bytes([a[0], a[1], a[2], a[3], 0x01, p[0], p[1], p[2], 15] + [0] * 7)
    auth = bytearray(aes(sk, nonce))
    for i in range(15):
        auth[i] ^= p[i + 5]
    tag = aes(sk, bytes(auth))
    p[3], p[4] = tag[0], tag[1]
    iv = bytes([0, a[0], a[1], a[2], a[3], 0x01, p[0], p[1], p[2]] + [0] * 7)
    stream = aes(sk, iv)
    for i in range(15):
        p[i + 5] ^= stream[i]
    return bytes(p)


def decrypt_notification(sk: bytes, macb: bytes, data) -> bytes:
    """Decrypt a notification from CHAR_NOTIFY (bytes 7.. are encrypted)."""
    p = bytearray(data)
    if len(p) < 8:
        return bytes(p)
    a = macb
    iv = [a[0], a[1], a[2], p[0], p[1], p[2], p[3], p[4]] + [0] * 8
    stream = aes(sk, bytes([0] + iv[:15]))
    for i in range(len(p) - 7):
        p[i + 7] ^= stream[i]
    return bytes(p)


def parse_status(plain) -> list[dict]:
    """Light records in a decrypted 0xDC notification.

    Each: {"id", "on", "brightness" 0..100, "rgb_mode", "temp" 0..100 or None, "rgb" (r,g,b) or None}.
    A record whose second byte is 0 is an empty slot (or a light the mesh lost) and is skipped."""
    p = bytes(plain)
    if len(p) < 18 or p[7] != OP_STATUS:
        return []
    out = []
    for off in (10, 14):
        rec = p[off:off + 4]
        if len(rec) < 4 or rec[1] == 0:
            continue
        bright = rec[2]
        rgb_mode = bright >= 128
        if rgb_mode:
            bright -= 128
            c = rec[3]
            rgb = (round(((c & 0xE0) >> 5) * 255 / 7), round(((c & 0x1C) >> 2) * 255 / 7),
                   round((c & 0x03) * 255 / 3))
            temp = None
        else:
            rgb = None
            temp = rec[3]
        out.append({"id": rec[0], "on": bright > 0, "brightness": min(bright, 100), "rgb_mode": rgb_mode,
                    "temp": temp, "rgb": rgb})
    return out


# Command helpers -> (opcode, params)
def cmd_power(on: bool):
    return OP_POWER, [1 if on else 0]


def cmd_brightness(level: int):
    return OP_BRIGHTNESS, [max(0, min(100, int(round(level))))]


def cmd_temp(temp: int):
    return OP_COLOR, [COLOR_TEMP, max(0, min(100, int(round(temp))))]


def cmd_rgb(r: int, g: int, b: int):
    return OP_COLOR, [COLOR_RGB] + [max(0, min(255, int(v))) for v in (r, g, b)]
