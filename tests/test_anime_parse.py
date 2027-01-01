"""日漫字幕组标题解析：一期修复回归（真实存量标题格式）。"""
from __future__ import annotations

import unittest

from reelay.core import tmdb
from reelay.core.parse_rules import fansub_fields, regex_fields


class TestFansubParse(unittest.TestCase):
    def test_slash_names_bracket_episode(self):
        f = regex_fields("[绿茶字幕组] 青之箱 第二季 / Ao no Hako S2 [09][WebRip][1080p][简繁日内封]",
                         source="mikan")
        self.assertEqual(f["title"], "青之箱")
        self.assertEqual(f["title_candidates"], ["青之箱", "Ao no Hako"])
        self.assertEqual((f["season"], f["episodes"], f["media_type"]), (2, [9], "anime"))

    def test_slash_aliases_without_spaces_collection(self):
        # 无空格斜杠多译名合集：组名括号不是片名，三个译名都是候选；
        # 另拼组合候选（系列通称+本作尾巴），短名精确命中第一作时靠它认对本作
        for text in ("【驯兽师联盟】 数码宝贝/数码暴龙/数码兽驯兽师 [BDrip][HEVC][1080p][Main10][简繁日字幕]",
                     "【驯兽师联盟】数码宝贝/数码暴龙/数码兽驯兽师[BDrip][HEVC][1080p][Main10][简繁日字幕]"):
            f = regex_fields(text, source="mikan")
            self.assertEqual(f["title_candidates"][:3], ["数码宝贝", "数码暴龙", "数码兽驯兽师"])
            self.assertIn("数码宝贝驯兽师", f["title_candidates"])
            self.assertEqual(f["media_type"], "anime")

    def test_star_new_anime_bracket_title(self):
        f = regex_fields("【喵萌奶茶屋】★01月新番★[魂环 / Spirit Circle][03][1080p][繁日双语]",
                         source="mikan")
        self.assertEqual(f["title"], "魂环")
        self.assertEqual(f["title_candidates"], ["魂环", "Spirit Circle"])
        self.assertEqual(f["episodes"], [3])

    def test_dash_episode(self):
        f = regex_fields("[LoliHouse] 侦探已经，死了。 第二季 / Tantei wa Mou, Shindeiru. S2 - 13",
                         source="nyaa_anime")
        self.assertEqual(f["title"], "侦探已经，死了。")
        self.assertEqual((f["season"], f["episodes"]), (2, [13]))

    def test_all_bracket_guoman(self):
        f = regex_fields("[GM-Team][国漫][吞噬星空][Swallowed Star][2021][256][AVC][GB][1080P]",
                         source="mikan")
        self.assertEqual(f["title"], "吞噬星空")
        self.assertEqual(f["title_candidates"], ["吞噬星空", "Swallowed Star"])
        self.assertEqual((f["year"], f["episodes"]), (2021, [256]))

    def test_range_episodes_and_arc_suffix(self):
        f = regex_fields("[个人制作合集][ANi] 小书痴的下克上 为了成为图书管理员不择手段！领主的养女 - 01-24 [1080P][Baha][WEB-DL]",
                         source="mikan")
        self.assertEqual(f["episodes"], list(range(1, 25)))
        g = regex_fields("[猎户压制部] 东京复仇者 三天战争篇 / Tokyo Revengers：Santen Sensou [13] [1080p] [简日内嵌]",
                         source="dmhy")
        self.assertIn("东京复仇者", g["title_candidates"])
        self.assertEqual(g["episodes"], [13])

    def test_movie_trilingual(self):
        f = regex_fields("[AI-Raws] 你的名字。 Your Name. 君の名は。 4K DCPRip MKV", source="mikan")
        self.assertEqual(f["title"], "你的名字")
        self.assertIn("君の名は", f["title_candidates"])
        self.assertEqual(f["media_type"], "anime")

    def test_wrapped_web_source_message(self):
        f = regex_fields("《[LoliHouse] 萤火虫的出嫁 / Hotaru no Yomeiri - 12 [WebRip 1080p HEVC-10bit AAC][简繁内封字幕][END]》",
                         source="mikan")
        self.assertEqual((f["title"], f["episodes"], f["media_type"]), ("萤火虫的出嫁", [12], "anime"))

    def test_scene_style_anime_source(self):
        f = regex_fields("[ToonsHub] One Piece EP1166 1080p CR WEB-DL DUAL AAC2.0 H.264",
                         source="nyaa_anime")
        self.assertEqual(f["title"], "One Piece")
        self.assertEqual(f["episodes"], [1166])

    def test_non_fansub_unchanged(self):
        # 括号里就是片名本身、普通影视消息不被字幕组解析误伤
        self.assertIsNone(fansub_fields("【繁花】2023 国产剧 S01E05 1080p"))
        f = regex_fields("【繁花】2023 国产剧 S01E05 1080p")
        self.assertEqual((f["title"], f["media_type"], f["episodes"]), ("繁花", "tv", [5]))
        f = regex_fields("名称：繁花 (2023)\n第 1-3 集 4K")
        self.assertEqual((f["title"], f["episodes"]), ("繁花", [1, 2, 3]))

    def test_pure_numeric_segment_is_episode_not_candidate(self):
        # 「中文名 / 01」：01 是集号，绝不能作片名候选拿去搜 TMDB
        f = regex_fields("[字幕组] 画完这个再去死 / 01 [1080p]", source="mikan")
        self.assertEqual(f["title_candidates"], ["画完这个再去死"])
        self.assertEqual(f["episodes"], [1])

    def test_bare_episode_range_parsed_not_candidate(self):
        # 裸集数段 01-12 是集数范围：解析为 1..12 集，片名不带尾巴、候选不含数字段
        for text in ("[字幕组] 画完这个再去死 01-12 [1080p][简繁内封]",
                     "[字幕组] 启程的魔王城 / 01-12 [1080p]"):
            f = regex_fields(text, source="mikan")
            self.assertEqual(f["episodes"], list(range(1, 13)), text)
            self.assertTrue(all(any(ch.isalpha() for ch in c) for c in f["title_candidates"]), text)
        f = regex_fields("[字幕组] 画完这个再去死 / Egakimi 01-12 [1080p]", source="mikan")
        self.assertEqual(f["title_candidates"], ["画完这个再去死", "Egakimi"])
        self.assertEqual(f["episodes"], list(range(1, 13)))

    def test_real_stock_title_slash_range(self):
        # 存量实证格式：无空格斜杠双名 + S01 + 竖线后裸集数段
        f = regex_fields("[7³ACG] 画完这个再去死/Kore Kaite Shine S01 | 01-12 [简繁字幕] BDrip 1080p AV1 OPUS 2.0",
                         source="mikan")
        self.assertEqual(f["title_candidates"], ["画完这个再去死", "Kore Kaite Shine"])
        self.assertEqual((f["season"], f["episodes"]), (1, list(range(1, 13))))

    def test_anime_source_defaults_anime(self):
        for source in ("mikan", "nyaa_anime", "dmhy"):
            self.assertEqual(regex_fields("某动画电影 2026", source=source)["media_type"], "anime")


class TestTmdbAntiMismatch(unittest.TestCase):
    def test_one_char_suffix_is_different_work(self):
        # 海贼王 vs 海贼王女：只差一字是另一部作品，不能靠包含关系刷分
        self.assertLess(tmdb.title_similarity("海贼王", {"name": "海贼王女"}), 0.6)

    def test_arc_suffix_still_matches(self):
        self.assertGreaterEqual(tmdb.title_similarity("东京复仇者三天战争篇", {"name": "东京复仇者"}), 0.6)


if __name__ == "__main__":
    unittest.main()
