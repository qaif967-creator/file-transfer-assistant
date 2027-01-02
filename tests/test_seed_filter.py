#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""种子地址过滤单元测试：虚拟代理 IP、本机自身 IP、回环与种子持久化。"""
import json
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import peer_sync


SELF_IP = "192.168.43.110"


def _patch_local_ips():
    return mock.patch.object(peer_sync, "_local_ipv4_addrs", return_value={SELF_IP})


class SeedFilterTests(unittest.TestCase):
    def test_is_virtual_proxy_ip(self):
        self.assertTrue(peer_sync.is_virtual_proxy_ip("198.18.0.1"))
        self.assertTrue(peer_sync.is_virtual_proxy_ip("198.19.255.254"))
        self.assertTrue(peer_sync.is_virtual_proxy_ip(" 198.18.0.1 "))
        self.assertFalse(peer_sync.is_virtual_proxy_ip("192.168.43.199"))
        self.assertFalse(peer_sync.is_virtual_proxy_ip("198.20.0.1"))
        self.assertFalse(peer_sync.is_virtual_proxy_ip(""))
        self.assertFalse(peer_sync.is_virtual_proxy_ip(None))
        self.assertFalse(peer_sync.is_virtual_proxy_ip("example.local"))

    def test_is_self_ip(self):
        with _patch_local_ips():
            self.assertTrue(peer_sync.is_self_ip(SELF_IP))
            self.assertTrue(peer_sync.is_self_ip(SELF_IP, include_loopback=False))
            self.assertFalse(peer_sync.is_self_ip("192.168.43.199"))
            self.assertFalse(peer_sync.is_self_ip("198.18.0.1"))
            self.assertTrue(peer_sync.is_self_ip("127.0.0.1"))
            self.assertTrue(peer_sync.is_self_ip("localhost"))
            self.assertFalse(peer_sync.is_self_ip("127.0.0.1", include_loopback=False))
            self.assertFalse(peer_sync.is_self_ip("localhost", include_loopback=False))

    def test_add_seed_rejects_invalid_and_accepts_lan_peer(self):
        tmp = Path(tempfile.mkdtemp(prefix="ld_seed_add_"))
        try:
            with _patch_local_ips():
                cfg = peer_sync.NodeConfig(tmp / "cfg", group_key="a" * 48, node_name="test-node")
                cfg.add_seed("198.18.0.1", 18765)
                cfg.add_seed("127.0.0.1", 18765)
                cfg.add_seed("localhost", 18765)
                cfg.add_seed(SELF_IP, 18765)
                self.assertEqual(cfg.seeds, [])
                cfg.add_seed("192.168.43.199", 18765)
                self.assertEqual(cfg.seeds, ["192.168.43.199:18765"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_load_filters_invalid_seeds_but_keeps_lan_and_loopback(self):
        tmp = Path(tempfile.mkdtemp(prefix="ld_seed_load_"))
        try:
            data_dir = tmp / "cfg"
            data_dir.mkdir(parents=True, exist_ok=True)
            raw = {
                "node_id": "n" * 32,
                "group_key": "b" * 48,
                "node_name": "test-node",
                "seeds": [
                    "198.18.0.1:18765",
                    f"{SELF_IP}:18765",
                    "192.168.43.199:18765",
                    "127.0.0.1:19999",
                ],
            }
            (data_dir / "peer_config.json").write_text(
                json.dumps(raw, ensure_ascii=False), encoding="utf-8"
            )
            with _patch_local_ips():
                cfg = peer_sync.NodeConfig(data_dir)
            self.assertEqual(cfg.seeds, ["192.168.43.199:18765", "127.0.0.1:19999"])
            persisted = json.loads((data_dir / "peer_config.json").read_text(encoding="utf-8"))
            self.assertEqual(persisted["seeds"], ["192.168.43.199:18765", "127.0.0.1:19999"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_active_targets_skips_virtual_proxy_and_self_ip(self):
        tmp = Path(tempfile.mkdtemp(prefix="ld_seed_targets_"))
        try:
            with _patch_local_ips():
                cfg = peer_sync.NodeConfig(tmp / "cfg", group_key="c" * 48, node_name="test-node")
                cfg.seeds = [
                    "198.18.0.1:18766",
                    f"{SELF_IP}:18766",
                    "192.168.43.199:18765",
                    "127.0.0.1:19999",
                ]
                engine = peer_sync.SyncEngine.__new__(peer_sync.SyncEngine)
                engine.config = cfg
                engine.port = 18765
                engine._peers_lock = threading.RLock()
                engine._peers = {
                    "addr:198.18.0.1:18765": {
                        "node_id": None, "host": "198.18.0.1", "port": 18765,
                        "name": "fake", "platform": "unknown", "last_seen": 0.0,
                    },
                    f"addr:{SELF_IP}:18765": {
                        "node_id": None, "host": SELF_IP, "port": 18765,
                        "name": "self", "platform": "unknown", "last_seen": 0.0,
                    },
                    "addr:192.168.43.199:18765": {
                        "node_id": None, "host": "192.168.43.199", "port": 18765,
                        "name": "peer", "platform": "unknown", "last_seen": 0.0,
                    },
                }
                targets = engine.active_targets()
            addrs = sorted(f"{t['host']}:{t['port']}" for t in targets)
            self.assertEqual(addrs, ["127.0.0.1:19999", "192.168.43.199:18765"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
