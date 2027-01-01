"""Test device import using only synthetic data."""

import json
from unittest import TestCase

from custom_components.midea_ac.lan_backup import (MAX_BYTES, local_host,
                                                   parse_backup)


class TestBackup(TestCase):
    """Check supported and deliberately rejected inputs."""

    def setUp(self):
        self.record = {
            "device_id": 123456789, "type": 172, "protocol": 3,
            "ip_address": "192.168.99.8", "port": 6444, "subtype": 1,
            "token": "ab" * 64, "key": "CD" * 32, "name": "Synthetic AC",
        }

    def test_normal(self):
        result = parse_backup(json.dumps(self.record, indent=2).encode())
        self.assertEqual(result.device_id, self.record["device_id"])
        self.assertEqual(result.host, self.record["ip_address"])
        self.assertEqual(result.port, 6444)
        self.assertEqual(result.token, self.record["token"])
        self.assertEqual(result.key, self.record["key"])
        self.assertNotIn(result.token, repr(result))
        self.assertNotIn(result.key, repr(result))
        self.assertFalse(hasattr(result, "name"))

    def test_numeric_strings_and_bom(self):
        data = self.record | {"device_id": "123456789",
                              "port": "6444", "protocol": "3"}
        result = parse_backup(json.dumps(data).encode("utf-8-sig"))
        self.assertEqual(result.port, 6444)
        self.assertEqual(result.device_id, 123456789)

    def test_missing(self):
        for name in ("device_id", "protocol", "type", "ip_address", "port", "token", "key"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                parse_backup(json.dumps(
                    {k: v for k, v in self.record.items() if k != name}).encode())

    def test_invalid_fields(self):
        for change in (
            {"device_id": True}, {"device_id": -1}, {"device_id": 2**48},
            {"device_id": 12.5}, {"device_id": "0"}, {
                "port": False}, {"port": 65536},
            {"port": 0}, {"protocol": 2}, {
                "protocol": 4}, {"type": 1}, {"tls": True},
            {"token": "xx"*64}, {"key": "11"*31}, {"key": None}, {"token": []},
            {"username": "abc"}, {"password": "dummy"}, {"account": "dummy"},
            {"private_key": "dummy"}, {"ip_address": "127.0.0.1"},
        ):
            with self.subTest(field=list(change)), self.assertRaises(ValueError):
                parse_backup(json.dumps(self.record | change).encode())

    def test_lan_hosts(self):
        for good in ("10.1.2.3", "172.31.0.5", "192.168.88.6"):
            self.assertEqual(local_host(good), good)
        for bad in ("127.0.0.1", "169.254.2.2", "224.0.0.1", "172.32.0.1",
                    "0.0.0.0", "::1", "example.org", "https://10.1.1.1", 50):
            with self.subTest(host=bad), self.assertRaises(ValueError):
                local_host(bad)

    def test_invalid_documents(self):
        duplicate = json.dumps(self.record)[:-1] + ', "port": 6444}'
        for data in (b'{}', b'[]', b'null', b'\xff', duplicate.encode(), b'[' * 1200,
                     b' ' * (MAX_BYTES + 1), b'{"password":"dummy"}', b'{bad'):
            with self.assertRaisesRegex(ValueError, "^Invalid V3 AC device backup$"):
                parse_backup(data)
