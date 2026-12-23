"""telink.py must produce byte-for-byte what the reference implementation (google/python-dimond) does.

The reference functions below are copied from dimond (Apache-2.0) with only the AES library swapped
(pycryptodome -> cryptography, same AES-128-ECB)."""
import os
import random
import unittest

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

import telink


# ----------------------------------------------------------- reference (python-dimond)
def ref_encrypt(key, data):
    k = Cipher(algorithms.AES(bytes(reversed(key))), modes.ECB()).encryptor()
    data = reversed(list(k.update(bytes(reversed(data))) + k.finalize()))
    return [d for d in data]


def ref_generate_sk(name, password, data1, data2):
    name = name.ljust(16, chr(0))
    password = password.ljust(16, chr(0))
    key = [ord(a) ^ ord(b) for a, b in zip(name, password)]
    data = data1[0:8]
    data += data2[0:8]
    return ref_encrypt(key, data)


def ref_key_encrypt(name, password, key):
    name = name.ljust(16, chr(0))
    password = password.ljust(16, chr(0))
    data = [ord(a) ^ ord(b) for a, b in zip(name, password)]
    return ref_encrypt(key, data)


def ref_encrypt_packet(sk, address, packet):
    auth_nonce = [address[0], address[1], address[2], address[3], 0x01,
                  packet[0], packet[1], packet[2], 15, 0, 0, 0, 0, 0, 0, 0]
    authenticator = ref_encrypt(sk, auth_nonce)
    for i in range(15):
        authenticator[i] = authenticator[i] ^ packet[i + 5]
    mac = ref_encrypt(sk, authenticator)
    for i in range(2):
        packet[i + 3] = mac[i]
    iv = [0, address[0], address[1], address[2], address[3], 0x01, packet[0],
          packet[1], packet[2], 0, 0, 0, 0, 0, 0, 0]
    temp_buffer = ref_encrypt(sk, iv)
    for i in range(15):
        packet[i + 5] ^= temp_buffer[i]
    return packet


def ref_decrypt_packet(sk, address, packet):
    iv = [address[0], address[1], address[2], packet[0], packet[1], packet[2],
          packet[3], packet[4], 0, 0, 0, 0, 0, 0, 0, 0]
    plaintext = [0] + iv[0:15]
    result = ref_encrypt(sk, plaintext)
    for i in range(len(packet) - 7):
        packet[i + 7] ^= result[i]
    return packet


def ref_send_packet_plain(count, vendor, target, command, data):
    packet = [0] * 20
    packet[0] = count & 0xff
    packet[1] = count >> 8 & 0xff
    packet[5] = target & 0xff
    packet[6] = (target >> 8) & 0xff
    packet[7] = command
    packet[8] = vendor & 0xff
    packet[9] = (vendor >> 8) & 0xff
    for i in range(len(data)):
        packet[10 + i] = data[i]
    return packet


def ref_macdata(mac):
    m = mac.split(':')
    return [int(m[5], 16), int(m[4], 16), int(m[3], 16), int(m[2], 16), int(m[1], 16), int(m[0], 16)]


class MatchesReference(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(1234)

    def rand(self, n):
        return bytes(self.rng.randrange(256) for _ in range(n))

    def test_aes_known_answer(self):
        # FIPS-197 C.1 vector, fed through Telink's byte reversal both ways
        key = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
        pt = bytes.fromhex("00112233445566778899aabbccddeeff")
        ct = bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a")
        self.assertEqual(telink.aes(bytes(reversed(key)), bytes(reversed(pt))), bytes(reversed(ct)))

    def test_login_request(self):
        for name, pw in [("A1B2C3D4E5F6", "123456789"), ("telink_mesh1", "123"), ("x" * 20, "y")]:
            rand8 = self.rand(8)
            pkt, used = telink.login_request(name, pw, rand8)
            data = list(rand8) + [0] * 8
            ref = [0x0c] + data[0:8] + ref_key_encrypt(name[:16], pw[:16], data)[0:8]
            self.assertEqual(list(pkt), ref)
            self.assertEqual(used, rand8)
            self.assertEqual(len(pkt), 17)

    def test_session_key(self):
        rand8 = self.rand(8)
        reply = bytes([0x0D]) + self.rand(8)
        sk = telink.session_key("MESH", "4242", rand8, reply)
        self.assertEqual(list(sk), ref_generate_sk("MESH", "4242", list(rand8), list(reply[1:9])))

    def test_command_and_encryption(self):
        mac = "34:13:43:65:9D:AD"
        self.assertEqual(list(telink.mac_bytes(mac)), ref_macdata(mac))
        sk = self.rand(16)
        for target, (op, params) in [(5, telink.cmd_power(True)), (0xFFFF, telink.cmd_brightness(40)),
                                     (3, telink.cmd_temp(70)), (7, telink.cmd_rgb(255, 10, 99))]:
            seq = self.rng.randrange(0xFFFF)
            plain = telink.build_command(seq, target, op, params)
            ref_plain = ref_send_packet_plain(seq, 0x0211, target, op, params)
            self.assertEqual(list(plain), ref_plain)
            enc = telink.encrypt_packet(sk, telink.mac_bytes(mac), plain)
            self.assertEqual(list(enc), ref_encrypt_packet(list(sk), ref_macdata(mac), list(ref_plain)))
            self.assertEqual(len(enc), 20)
            self.assertNotEqual(bytes(enc[5:]), bytes(plain[5:]))

    def test_decrypt_notification(self):
        mac = "34:13:43:A7:9F:FF"
        sk = self.rand(16)
        for n in (8, 19, 20):
            data = self.rand(n)
            self.assertEqual(list(telink.decrypt_notification(sk, telink.mac_bytes(mac), data)),
                             ref_decrypt_packet(list(sk), ref_macdata(mac), list(data)))

    def test_decrypt_is_an_xor_stream(self):
        # applying the notification cipher twice gives the original back (it is a keystream XOR)
        sk, macb = self.rand(16), telink.mac_bytes("34:13:43:65:C4:0B")
        data = self.rand(20)
        once = telink.decrypt_notification(sk, macb, data)
        self.assertEqual(telink.decrypt_notification(sk, macb, once), data)


class Packets(unittest.TestCase):
    def test_status_parse(self):
        p = bytearray(20)
        p[7] = telink.OP_STATUS
        p[10:14] = bytes([3, 1, 75, 40])          # light 3: on 75 %, temp 40
        p[14:18] = bytes([9, 1, 128 + 50, 0xE3])  # light 9: rgb mode 50 %, r=7 g=0 b=3
        recs = telink.parse_status(p)
        self.assertEqual(recs[0], {"id": 3, "on": True, "brightness": 75, "rgb_mode": False, "temp": 40,
                                   "rgb": None})
        self.assertEqual(recs[1]["id"], 9)
        self.assertTrue(recs[1]["rgb_mode"])
        self.assertEqual(recs[1]["brightness"], 50)
        self.assertEqual(recs[1]["rgb"], (255, 0, 255))

    def test_status_skips_empty_and_off(self):
        p = bytearray(20)
        p[7] = telink.OP_STATUS
        p[10:14] = bytes([4, 1, 0, 20])   # off
        p[14:18] = bytes([0, 0, 0, 0])    # empty slot
        recs = telink.parse_status(p)
        self.assertEqual(len(recs), 1)
        self.assertFalse(recs[0]["on"])
        self.assertEqual(telink.parse_status(bytes(20)), [])

    def test_login_reply(self):
        self.assertTrue(telink.login_accepted(bytes([0x0D]) + bytes(8)))
        self.assertFalse(telink.login_accepted(bytes([0x0E])))
        self.assertFalse(telink.login_accepted(b""))

    def test_clamping_and_macs(self):
        self.assertEqual(telink.cmd_brightness(140)[1], [100])
        self.assertEqual(telink.cmd_temp(-5)[1], [5, 0])
        self.assertEqual(telink.cmd_rgb(300, -1, 5)[1], [4, 255, 0, 5])
        self.assertEqual(telink.normalize_mac("341343659dad"), "34:13:43:65:9D:AD")
        self.assertEqual(telink.reversed_mac("34:13:43:65:9D:AD"), "AD:9D:65:43:13:34")
        with self.assertRaises(ValueError):
            telink.normalize_mac("nope")
        with self.assertRaises(ValueError):
            telink.build_command(1, 1, 1, list(range(11)))

    def test_random_login_bytes(self):
        a, _ = telink.login_request("n", "p")
        b, _ = telink.login_request("n", "p")
        self.assertNotEqual(a, b)
        self.assertEqual(len(os.urandom(8)), 8)


if __name__ == "__main__":
    unittest.main()
