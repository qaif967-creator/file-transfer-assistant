#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Audit fixes: platform -> device_type mapping and peer platform defaults."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import peer_sync


class AuditFixTests(unittest.TestCase):
    def _make_engine(self, tmp: Path):
        cfg = peer_sync.NodeConfig(tmp / "cfg", group_key="a" * 48, node_name="test-node")
        store = peer_sync.HistoryStore(tmp / "store", cfg)
        engine = peer_sync.SyncEngine(
            store, cfg, port=18888, data_dir=tmp / "store",
            broadcast_fn=lambda _m: None,
            devices_changed_fn=None,
            lan_ip_fn=lambda: "127.0.0.1",
            resolve_file_fn=None,
            udp_enabled=False,
        )
        engine.stop()
        return engine

    def test_platform_to_device_type(self):
        for p in ("windows", "Windows", "macos", "darwin", "linux", "desktop"):
            self.assertEqual(peer_sync._platform_to_device_type(p), "desktop", p)
        for p in ("android", "Android", "ios", "phone"):
            self.assertEqual(peer_sync._platform_to_device_type(p), "phone", p)
        for p in ("tablet", "ipad", "iPad"):
            self.assertEqual(peer_sync._platform_to_device_type(p), "tablet", p)
        for p in ("", "unknown", "  ", "freebsd"):
            self.assertEqual(peer_sync._platform_to_device_type(p), "unknown", p)

    def test_register_peer_platform_default_and_preserve(self):
        with tempfile.TemporaryDirectory() as td:
            engine = self._make_engine(Path(td))
            try:
                self.assertTrue(engine._register_peer("node-u", "127.0.0.1", 19999, "U", ""))
                self.assertEqual(engine._peers["id:node-u"]["platform"], "unknown")

                engine._register_peer("node-u", "127.0.0.1", 19999, "U", "linux")
                self.assertEqual(engine._peers["id:node-u"]["platform"], "linux")
                engine._register_peer("node-u", "127.0.0.1", 19999, "U", "")
                self.assertEqual(engine._peers["id:node-u"]["platform"], "linux")

                # addr: entry updates stale name/platform when new values are non-empty
                engine._register_peer(None, "127.0.0.1", 20001, "old", "android")
                engine._register_peer(None, "127.0.0.1", 20001, "new", "macos")
                p = engine._peers["addr:127.0.0.1:20001"]
                self.assertEqual(p["name"], "new")
                self.assertEqual(p["platform"], "macos")
                engine._register_peer(None, "127.0.0.1", 20001, "", "")
                self.assertEqual(p["name"], "new")
                self.assertEqual(p["platform"], "macos")
            finally:
                engine.stop()

    def test_online_peer_devices_does_not_default_unknown_to_phone(self):
        with tempfile.TemporaryDirectory() as td:
            engine = self._make_engine(Path(td))
            try:
                cases = {
                    "u": ("", "unknown"),
                    "l": ("linux", "desktop"),
                    "m": ("macos", "desktop"),
                    "w": ("windows", "desktop"),
                    "a": ("android", "phone"),
                    "t": ("tablet", "tablet"),
                }
                for i, (name, (platform, _expect)) in enumerate(cases.items()):
                    engine._register_peer(f"n-{name}", "127.0.0.1", 20100 + i, name, platform)
                devices = {d["device_name"]: d["device_type"] for d in engine.online_peer_devices()}
                for name, (_platform, expect) in cases.items():
                    self.assertEqual(devices.get(name), expect, name)
            finally:
                engine.stop()

    def test_notify_running_instance_requires_ok_true(self):
        import app

        class _FakeResp:
            def __init__(self, status, body):
                self.status = status
                self._body = body

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def run_with(status, payload):
            body = json.dumps(payload).encode("utf-8")
            with mock.patch.object(
                app.urllib.request, "urlopen", return_value=_FakeResp(status, body)
            ):
                return app._notify_running_instance()

        self.assertFalse(run_with(200, {"ok": False}))
        self.assertTrue(run_with(200, {"ok": True}))


if __name__ == "__main__":
    unittest.main()
