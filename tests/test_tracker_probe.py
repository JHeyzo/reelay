"""BitTorrent Tracker 活跃度探测（tracker_probe）单元测试（不联网）。"""
from __future__ import annotations

import base64
import struct
import unittest
from unittest.mock import MagicMock, patch

from reelay.core import tracker_probe


class TestTrackerProbe(unittest.TestCase):
    def setUp(self):
        tracker_probe._probe_cache.clear()

    def test_extract_infohash_hex_base32_and_invalid(self):
        h = "a" * 40
        self.assertEqual(tracker_probe.extract_infohash(h.upper()), h)
        self.assertEqual(tracker_probe.extract_infohash(f"magnet:?xt=urn:btih:{h}&dn=test"), h)
        b32 = base64.b32encode(bytes.fromhex(h)).decode("ascii")
        self.assertEqual(tracker_probe.extract_infohash(f"magnet:?xt=urn:btih:{b32}"), h)
        self.assertIsNone(tracker_probe.extract_infohash(""))
        self.assertIsNone(tracker_probe.extract_infohash("not-a-hash"))

    def test_bdecode_all_types(self):
        raw = b"d5:filesd20:" + (b"\x11" * 20) + b"d8:completei42e10:incompletei7eee4:listli1e3:abcee"
        decoded, end = tracker_probe._bdecode(raw, 0)
        self.assertEqual(end, len(raw))
        self.assertEqual(decoded[b"files"][b"\x11" * 20][b"complete"], 42)
        self.assertEqual(decoded[b"files"][b"\x11" * 20][b"incomplete"], 7)
        self.assertEqual(decoded[b"list"], [1, b"abc"])

    def test_classify_liveness(self):
        self.assertEqual(tracker_probe.classify_liveness(20, 0), "unknown")
        self.assertEqual(tracker_probe.classify_liveness(15, 1), "hot")
        self.assertEqual(tracker_probe.classify_liveness(3, 1), "warm")
        self.assertEqual(tracker_probe.classify_liveness(0, 2), "cold")

    def test_udp_scrape_success_and_error_paths(self):
        h = "11" * 20
        tx_seq = [b"\x00\x00\x00\x01", b"\x00\x00\x00\x02"]
        conn_resp = struct.pack(">IIQ", 0, 1, 0x123456789ABCDEF0)
        scrape_resp = struct.pack(">IIIII", 2, 2, 18, 99, 4)

        fake_sock = MagicMock()
        fake_sock.recvfrom.side_effect = [(conn_resp, ("127.0.0.1", 1337)), (scrape_resp, ("127.0.0.1", 1337))]
        with patch.object(tracker_probe.socket, "socket", return_value=fake_sock), \
                patch.object(tracker_probe.os, "urandom", side_effect=tx_seq):
            out = tracker_probe._udp_scrape("tracker.test", 1337, [h], 1.0)
        self.assertEqual(out, {h: (18, 4)})
        fake_sock.close.assert_called_once()

        # 空批次直接返回空
        self.assertEqual(tracker_probe._udp_scrape("tracker.test", 1337, [], 1.0), {})

        # OSError 返回 None
        bad_sock = MagicMock()
        bad_sock.sendto.side_effect = OSError("network down")
        with patch.object(tracker_probe.socket, "socket", return_value=bad_sock):
            self.assertIsNone(tracker_probe._udp_scrape("tracker.test", 1337, [h], 1.0))

        # 事务 ID 不匹配返回 None
        bad_tx_sock = MagicMock()
        bad_tx_sock.recvfrom.return_value = (struct.pack(">IIQ", 0, 999, 1), ("127.0.0.1", 1337))
        with patch.object(tracker_probe.socket, "socket", return_value=bad_tx_sock), \
                patch.object(tracker_probe.os, "urandom", return_value=b"\x00\x00\x00\x01"):
            self.assertIsNone(tracker_probe._udp_scrape("tracker.test", 1337, [h], 1.0))

    def test_http_scrape_success_and_invalid(self):
        h = "22" * 20
        body = b"d5:filesd20:" + bytes.fromhex(h) + b"d8:completei12e10:incompletei3eeee"
        fake_resp = MagicMock()
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.read.return_value = body
        with patch.object(tracker_probe.urllib.request, "urlopen", return_value=fake_resp):
            out = tracker_probe._http_scrape("http://tracker.test/scrape", [h], 1.0)
        self.assertEqual(out, {h: (12, 3)})

        self.assertEqual(tracker_probe._http_scrape("http://tracker.test/scrape", [], 1.0), {})

        fake_resp.read.return_value = b"not-bencode"
        with patch.object(tracker_probe.urllib.request, "urlopen", return_value=fake_resp):
            self.assertIsNone(tracker_probe._http_scrape("http://tracker.test/scrape", [h], 1.0))

    def test_probe_infohashes_merges_and_caches(self):
        h1, h2 = "aa" * 20, "bb" * 20
        self.assertEqual(tracker_probe.probe_infohashes(["invalid"]), ({}, 0))

        with patch.object(tracker_probe, "UDP_TRACKERS", (("t1", 80), ("t2", 80))), \
                patch.object(tracker_probe, "HTTP_TRACKERS", ("http://t3/scrape",)), \
                patch.object(tracker_probe, "_udp_scrape", side_effect=[{h1: (5, 1), h2: (0, 0)}, {h1: (15, 2)}]), \
                patch.object(tracker_probe, "_http_scrape", return_value=None):
            res, ok = tracker_probe.probe_infohashes([f"magnet:?xt=urn:btih:{h1}", h2, h1])
        self.assertEqual(ok, 2)
        self.assertEqual(res[h1]["seeders"], 15)
        self.assertEqual(res[h1]["status"], "hot")
        self.assertEqual(res[h2]["status"], "cold")

        # 命中 5 分钟缓存，不再发起网络请求
        with patch.object(tracker_probe, "_udp_scrape", side_effect=AssertionError("should use cache")), \
                patch.object(tracker_probe, "_http_scrape", side_effect=AssertionError("should use cache")):
            cached_res, cached_ok = tracker_probe.probe_infohashes([h1, h2])
        self.assertEqual(cached_ok, 2)
        self.assertEqual(cached_res[h1]["seeders"], 15)


if __name__ == "__main__":
    unittest.main()
