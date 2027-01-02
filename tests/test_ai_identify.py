"""脏标题 AI 识别：脏判定、批量合并、缓存与 TMDB 校验护栏。"""
from __future__ import annotations

import asyncio
import unittest
from unittest import mock

from reelay.core import ai, ai_identify
from reelay.core.collection_split import parse_movie_filename


class DirtyTitleTests(unittest.TestCase):
    def test_shaw_brothers_suffixes_are_dirty(self):
        # 邵氏合集真实命名：来源/语言标签残留判脏，走 AI 主路径
        self.assertTrue(parse_movie_filename("三十处男  邵氏  4K  国粤双语.mkv")["dirty"])
        self.assertTrue(parse_movie_filename("七煞_（邵氏）4K265.mp4")["dirty"])
        self.assertTrue(parse_movie_filename("一乐也  邵氏  4K  国粤双语.mkv")["dirty"])

    def test_fused_spec_code_cleaned_by_rule(self):
        parsed = parse_movie_filename("万箭穿心_4K265.mp4")
        self.assertEqual(parsed["title"], "万箭穿心")
        self.assertFalse(parsed["dirty"])

    def test_clean_titles_not_dirty(self):
        for fname in ("大内高手.mp4", "2001太空漫游.1968.1080p.mkv", "1917.2019.2160p.mkv",
                      "300勇士.2006.1080p.mkv", "四二八.1978.WEB-DL.4K.HEVC.AAC.mp4",
                      "Harry.Potter.and.the.Sorcerer's.Stone.2001.2160p.mkv"):
            self.assertFalse(parse_movie_filename(fname)["dirty"], fname)


class _FakeState:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value):
        self.data[key] = value


class IdentifyTitlesTests(unittest.TestCase):
    def test_batch_merge_and_cache(self):
        calls = []

        async def fake_complete(client, *, model, purpose, messages, schema, name, validate,
                                rule=None, task_id=None, timeout=60, invalid_retries=1, **extra):
            calls.append(messages[-1]["content"])
            lines = [line for line in messages[-1]["content"].splitlines() if line[:2].rstrip(".").isdigit()]
            items = [{"i": i, "t": f"片{i}", "o": "", "y": 1979, "m": "movie", "s": None, "e": [], "c": 0.9}
                     for i in range(len(lines))]
            return validate({"items": items}), 1

        state = _FakeState()
        raws = [f"脏标题{i} 邵氏 4K.mkv" for i in range(90)]
        with mock.patch.object(ai, "make_client", return_value=(object(), "test-model")), \
                mock.patch.object(ai, "complete_json", side_effect=fake_complete):
            out = asyncio.run(ai_identify.identify_titles(raws, state=state))
            self.assertEqual(len(out), 90)
            expected_batches = (90 + ai_identify.CHUNK_SIZE - 1) // ai_identify.CHUNK_SIZE
            self.assertEqual(len(calls), expected_batches)  # 90 条按 CHUNK_SIZE 分批合并
            calls.clear()
            out2 = asyncio.run(ai_identify.identify_titles(raws, state=state))
            self.assertEqual(len(out2), 90)
            self.assertEqual(calls, [])  # 缓存命中零调用

    def test_ai_unavailable_degrades(self):
        with mock.patch.object(ai, "make_client", return_value=(None, "m")):
            out = asyncio.run(ai_identify.identify_titles(["三十处男 邵氏.mkv"], state=_FakeState()))
            self.assertEqual(out, {})

    def test_validate_rejects_bad_index(self):
        with self.assertRaises(ValueError):
            ai_identify._validate({"items": [{"i": 5, "t": "x"}]}, 2)


if __name__ == "__main__":
    unittest.main()
