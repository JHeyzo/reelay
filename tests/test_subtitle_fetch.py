"""入库补字幕核心模块（subtitle_fetch）单元测试（不联网）。"""
from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from reelay.core import release, secret_store, subtitle_fetch
from reelay.core.contracts import ParsedResource
from tests.fakes import message


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


class _FakeProvider:
    source_name = "custom_sub"

    def __init__(self, cands=None, files=None, fail=False):
        self._cands = cands or []
        self._files = files or []
        self._fail = fail

    def subtitle_candidates(self, ctx):
        if self._fail:
            raise RuntimeError("provider boom")
        return self._cands

    def subtitle_download(self, cand):
        return self._files


class TestSubtitleFetch(unittest.TestCase):
    def _ctx(self, *, release_name: str = "Dune.2021.2160p.WEB-DL.mkv", season=None, episodes=None):
        ctx = message("《沙丘》 (2021)")
        ctx.parsed = ParsedResource(
            is_media=True,
            title="沙丘",
            year=2021,
            media_type="tv" if season else "movie",
            season=season,
            episodes=list(episodes or []),
            raw_fields={"tmdbid": 438631, "original_title": "Dune"},
        )
        ctx.meta["organize"] = {
            "plan": [{"source_name": release_name, "target_dir": "电影/沙丘 (2021)", "target_name": "沙丘 (2021).mkv"}]
        }
        return ctx

    def test_extract_subtitles_zip_rar_and_sniff(self):
        # ZIP：含路径穿越与非字幕文件，最多保留 40 个字幕
        entries = {f"dir/sub_{i:02d}.srt": b"1\n00:00:01,000 --> 00:00:02,000\nhi\n" for i in range(45)}
        entries["../evil.txt"] = b"ignore"
        files = subtitle_fetch.extract_subtitles(_zip_bytes(entries))
        self.assertEqual(len(files), 40)
        self.assertTrue(all("/" not in name and name.endswith(".srt") for name, _ in files))

        # RAR：走 7z 列表与单文件提取
        list_out = b"Path = sub.rar\nPath = nested/ep1.ass\nPath = readme.txt\n"
        ass_data = b"[Script Info]\nDialogue: 0,0:00:01.00,0:01:02.50,Default,,0,0,0,,hi\n"
        fake_runs = [
            subprocess.CompletedProcess(["7z"], 0, stdout=list_out, stderr=b""),
            subprocess.CompletedProcess(["7z"], 0, stdout=ass_data, stderr=b""),
        ]
        with patch.object(subtitle_fetch.shutil, "which", return_value="/usr/bin/7z"), \
                patch.object(subtitle_fetch.subprocess, "run", side_effect=fake_runs):
            rar_files = subtitle_fetch.extract_subtitles(b"Rar!\x1a\x07\x00dummy")
        self.assertEqual(rar_files, [("ep1.ass", ass_data)])

        # 直链按 hint_name 与内容嗅探
        self.assertEqual(subtitle_fetch.extract_subtitles(b"abc", "folder/demo.vtt"), [("demo.vtt", b"abc")])
        self.assertEqual(subtitle_fetch.extract_subtitles(b"1\n00:00:01,000 --> 00:00:02,000\n"),
                         [("subtitle.srt", b"1\n00:00:01,000 --> 00:00:02,000\n")])
        self.assertEqual(subtitle_fetch.extract_subtitles(ass_data), [("subtitle.ass", ass_data)])
        self.assertEqual(subtitle_fetch.extract_subtitles(b"plain binary"), [])

    def test_last_cue_sec_utf8_utf16_and_empty(self):
        srt = "1\n00:01:02,500 --> 01:02:03,250\n你好\n"
        self.assertAlmostEqual(subtitle_fetch.last_cue_sec("a.srt", srt.encode("utf-8")), 3723.25)
        self.assertAlmostEqual(subtitle_fetch.last_cue_sec("a.srt", srt.encode("utf-16")), 3723.25)
        self.assertIsNone(subtitle_fetch.last_cue_sec("a.srt", b"no timestamps here"))

    def test_candidates_assrt_error_does_not_block_external_provider(self):
        ctx = self._ctx(release_name="Show.S01E02.1080p.mkv", season=1, episodes=[2])
        ext = _FakeProvider(cands=[{"label": "Show.S01E02.chs.srt", "release_name": "Show.S01E02.1080p"}])
        bad_ext = _FakeProvider(fail=True)
        with secret_store.override(assrt_token="tok"), \
                patch.object(subtitle_fetch, "_get_json", side_effect=OSError("assrt down")):
            cands = subtitle_fetch.candidates(ctx, [bad_ext, ext])
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["source"], "custom_sub")

        assrt_payload = {"sub": {"subs": [{"id": 99, "native_name": "Show S01E02", "videoname": "Show.S01E02.1080p"}]}}
        with secret_store.override(assrt_token="tok"), \
                patch.object(subtitle_fetch, "_get_json", return_value=assrt_payload):
            cands2 = subtitle_fetch.candidates(ctx, [])
        self.assertEqual(len(cands2), 1)
        self.assertEqual((cands2[0]["source"], cands2[0]["season"], cands2[0]["episode"]), ("assrt", 1, 2))

    def test_download_url_and_files(self):
        detail_payload = {"sub": {"subs": [{"filelist": [{"f": "demo.srt", "url": "https://ex/demo.srt"}]}]}}
        srt = b"1\n00:00:01,000 --> 00:00:05,000\nhello\n"
        with secret_store.override(assrt_token="tok"), \
                patch.object(subtitle_fetch, "_get_json", return_value=detail_payload), \
                patch.object(subtitle_fetch, "_get", return_value=srt):
            files = subtitle_fetch.download_files({"source": "assrt", "id": 10})
        self.assertEqual(files, [("demo.srt", srt)])

        fallback_detail = {"sub": {"subs": [{"url": "https://ex/sub.zip"}]}}
        with secret_store.override(assrt_token="tok"), \
                patch.object(subtitle_fetch, "_get_json", return_value=fallback_detail):
            self.assertEqual(subtitle_fetch._download_url({"id": 10}), "https://ex/sub.zip")

        ext = _FakeProvider(files=[("ext.ass", b"[Script Info]\n")])
        self.assertEqual(subtitle_fetch.download_files({"source": "custom_sub"}, [ext]), [("ext.ass", b"[Script Info]\n")])

    def test_fetch_for_task_no_key_mounted_manual_reject_and_error(self):
        ctx = self._ctx()
        with secret_store.override(assrt_token=None):
            res = subtitle_fetch.fetch_for_task(ctx, providers=[])
        self.assertEqual(res["status"], "no_key")

        # 自动挂载成功
        srt = b"1\n00:00:01,000 --> 02:30:00,000\nok\n"
        ext = _FakeProvider(
            cands=[{"label": "Dune.2021.2160p.WEB-DL", "release_name": "Dune.2021.2160p.WEB-DL.mkv"}],
            files=[("dune.srt", srt)],
        )
        with tempfile.TemporaryDirectory() as td:
            strm_parent = Path(td) / "电影/沙丘 (2021)"
            strm_parent.mkdir(parents=True)
            with secret_store.override(assrt_token=None), \
                    patch.object(release, "subtitle_match_assessment",
                                 return_value={"score": 0.95, "tier": "auto", "action": "auto", "reasons": ["exact"]}):
                res_mount = subtitle_fetch.fetch_for_task(ctx, strm_dir=td, runtime_sec=9000, providers=[ext])
            self.assertEqual(res_mount["status"], "mounted")
            self.assertEqual(len(res_mount["mounted"]), 1)
            self.assertTrue(Path(res_mount["mounted"][0]).exists())

            # STRM 目录不存在 → auto_no_strm
            with secret_store.override(assrt_token=None), \
                    patch.object(release, "subtitle_match_assessment",
                                 return_value={"score": 0.95, "tier": "auto", "action": "auto", "reasons": ["exact"]}):
                res_no_strm = subtitle_fetch.fetch_for_task(ctx, strm_dir=str(Path(td) / "missing"), providers=[ext])
            self.assertEqual(res_no_strm["status"], "auto_no_strm")

        # manual 与 reject 路径
        with secret_store.override(assrt_token=None), \
                patch.object(release, "subtitle_match_assessment",
                             return_value={"score": 0.65, "tier": "manual", "action": "manual", "reasons": ["partial"]}):
            self.assertEqual(subtitle_fetch.fetch_for_task(ctx, download=False, providers=[ext])["status"], "manual")
        with secret_store.override(assrt_token=None), \
                patch.object(release, "subtitle_match_assessment",
                             return_value={"score": 0.2, "tier": "reject", "action": "reject", "reasons": ["bad"]}):
            self.assertEqual(subtitle_fetch.fetch_for_task(ctx, download=False, providers=[ext])["status"], "reject")

        # candidates 异常不阻断
        with patch.object(subtitle_fetch, "candidates", side_effect=RuntimeError("boom")):
            res_err = subtitle_fetch.fetch_for_task(ctx)
        self.assertEqual(res_err["status"], "error")
        self.assertIn("RuntimeError", res_err["error"])

    def test_get_rejects_oversized_payload(self):
        fake_resp = MagicMock()
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.read.return_value = b"x" * (subtitle_fetch._MAX_BYTES + 1)
        with patch.object(subtitle_fetch.urllib.request, "urlopen", return_value=fake_resp):
            with self.assertRaises(ValueError):
                subtitle_fetch._get("https://example.com/huge.zip")

        fake_resp.read.return_value = json.dumps({"ok": True}).encode()
        with patch.object(subtitle_fetch.urllib.request, "urlopen", return_value=fake_resp):
            self.assertEqual(subtitle_fetch._get_json("https://example.com/ok.json"), {"ok": True})


if __name__ == "__main__":
    unittest.main()
