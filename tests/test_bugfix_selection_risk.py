"""三 bug 回归：大包选片被大小过滤误杀、补集多集包挑单集、115 风控码 190044 与未知码熔断。"""
from __future__ import annotations

import unittest
from unittest import mock

from reelay.core.contracts import AlreadyStored, NeedsManual, ParsedResource
from reelay.providers.storage import auth115
from reelay.providers.storage.auth115 import errors
from reelay.providers.storage.selection import _select_video_items
from reelay.providers.storage.settings import P115_DEFAULTS

GB = 1_000_000_000


def _movie_pack(count: int = 50) -> list[dict]:
    """50 部电影合集：最大 30GB，选定的整蛊专家只有 2GB（< 最大 15%，旧逻辑被当花絮误杀）。"""
    items = [{"id": "big", "name": "Big.Movie.2020.2160p.mkv", "size": 30 * GB}]
    items += [{"id": str(i), "name": f"Movie.{i:02d}.2021.1080p.mkv", "size": (5 + i % 10) * GB}
              for i in range(count - 2)]
    items.append({"id": "chosen", "name": "整蛊专家.1991.1080p.mkv", "size": 2 * GB})
    return items


def _tv_pack(episodes=range(1, 11), season: int = 1) -> list[dict]:
    return [{"id": f"s{season}e{ep}", "name": f"Show.S{season:02d}E{ep:02d}.1080p.mkv", "size": GB}
            for ep in episodes]


class MovieSelectionBugfixTests(unittest.TestCase):
    def setUp(self):
        self.parsed = ParsedResource(is_media=True, media_type="movie", title="整蛊专家")

    def test_user_selected_small_movie_in_big_pack_is_not_filtered_out(self):
        sel = _select_video_items(
            _movie_pack(), self.parsed,
            hints={"movie_file": "整蛊专家.1991.1080p.mkv", "user_selected": True})
        self.assertEqual([f["id"] for f in sel["files"]], ["chosen"])

    def test_ai_chosen_filtered_out_is_manual_not_silent_wrong_movie(self):
        # 非 user_selected（AI 方案）保持大小过滤；chosen 被过滤后只剩别的片时明确转人工，
        # 绝不静默返回最大文件
        with self.assertRaises(NeedsManual):
            _select_video_items(
                _movie_pack(), self.parsed,
                hints={"movie_file": "整蛊专家.1991.1080p.mkv"})
        # 过滤后只剩 1 个的变体同样防住
        pair = [{"id": "big", "name": "Big.Movie.2020.2160p.mkv", "size": 30 * GB},
                {"id": "chosen", "name": "整蛊专家.1991.1080p.mkv", "size": 2 * GB}]
        with self.assertRaises(NeedsManual):
            _select_video_items(pair, self.parsed, hints={"movie_file": "整蛊专家.1991.1080p.mkv"})

    def test_chosen_missing_is_manual_not_another_movie(self):
        with self.assertRaises(NeedsManual):
            _select_video_items(
                _movie_pack(), self.parsed,
                hints={"movie_file": "不存在的片.2024.1080p.mkv", "user_selected": True})

    def test_keep_files_small_file_is_kept(self):
        items = [{"id": "big", "name": "Big.Movie.2020.2160p.mkv", "size": 30 * GB},
                 {"id": "small", "name": "整蛊专家.1991.1080p.mkv", "size": 2 * GB},
                 {"id": "other", "name": "Other.Movie.2022.1080p.mkv", "size": 20 * GB}]
        sel = _select_video_items(
            items, self.parsed,
            hints={"keep_files": ["整蛊专家.1991.1080p.mkv"], "user_selected": True})
        self.assertEqual([f["id"] for f in sel["files"]], ["small"])
        both = _select_video_items(
            items, self.parsed,
            hints={"keep_files": ["Big.Movie.2020.2160p.mkv", "整蛊专家.1991.1080p.mkv"],
                   "user_selected": True})
        self.assertEqual([f["id"] for f in both["files"]], ["big", "small"])


class WantedEpisodesBugfixTests(unittest.TestCase):
    def setUp(self):
        self.parsed = ParsedResource(is_media=True, media_type="tv", title="Show", season=1)

    def test_wanted_pairs_selects_only_missing_episode(self):
        sel = _select_video_items(
            _tv_pack(), self.parsed, stored=[(1, ep) for ep in range(1, 9)],
            hints={"wanted_pairs": [[1, 9]], "user_selected": True})
        self.assertEqual(sel["pairs"], [[1, 9]])
        self.assertEqual([f["id"] for f in sel["files"]], ["s1e9"])

    def test_wanted_episodes_with_parsed_season(self):
        sel = _select_video_items(
            _tv_pack(), self.parsed, stored=[(1, ep) for ep in range(1, 9)],
            hints={"wanted_episodes": [9, 10], "user_selected": True})
        self.assertEqual(sel["pairs"], [[1, 9], [1, 10]])

    def test_wanted_user_selected_stored_does_not_block_wash(self):
        sel = _select_video_items(
            _tv_pack(), self.parsed, stored=[(1, 9)],
            hints={"wanted_pairs": [[1, 9]], "user_selected": True})
        self.assertEqual(sel["pairs"], [[1, 9]])
        # 非 user_selected 时 wanted 仍减已入库
        with self.assertRaises(AlreadyStored):
            _select_video_items(
                _tv_pack(), self.parsed, stored=[(1, 9)],
                hints={"wanted_pairs": [[1, 9]]})

    def test_wanted_episode_missing_from_pack_is_manual_and_named(self):
        with self.assertRaises(NeedsManual) as caught:
            _select_video_items(
                _tv_pack(), self.parsed,
                hints={"wanted_pairs": [[1, 11]], "user_selected": True})
        self.assertIn("第 1 季第 11 集", str(caught.exception))

    def test_wanted_covered_by_multi_episode_file_still_manual(self):
        items = _tv_pack(range(1, 9)) + [
            {"id": "multi", "name": "Show.S01E09-E10.1080p.mkv", "size": 2 * GB}]
        with self.assertRaises(NeedsManual):
            _select_video_items(
                items, self.parsed, stored=[(1, ep) for ep in range(1, 9)],
                hints={"wanted_pairs": [[1, 9]], "user_selected": True})

    def test_wanted_intersects_message_scope(self):
        parsed = ParsedResource(is_media=True, media_type="tv", title="Show", season=1,
                                episodes=[9, 10])
        sel = _select_video_items(
            _tv_pack(), parsed, scope="message",
            hints={"wanted_pairs": [[1, 9]], "user_selected": True})
        self.assertEqual(sel["pairs"], [[1, 9]])

    def test_wanted_pairs_cross_season(self):
        items = _tv_pack(range(1, 4), season=1) + _tv_pack(range(1, 4), season=2)
        sel = _select_video_items(
            items, self.parsed,
            hints={"wanted_pairs": [[2, 2]], "user_selected": True})
        self.assertEqual(sel["pairs"], [[2, 2]])

    def test_duplicate_version_of_unwanted_episode_does_not_block(self):
        items = _tv_pack() + [{"id": "dup", "name": "Show.S01E01.2160p.mkv", "size": 2 * GB}]
        sel = _select_video_items(
            items, self.parsed, stored=[(1, ep) for ep in range(1, 9)],
            hints={"wanted_pairs": [[1, 9]], "user_selected": True})
        self.assertEqual(sel["pairs"], [[1, 9]])


class RiskErrnoBugfixTests(unittest.TestCase):
    def test_190044_is_risk(self):
        self.assertIn(190044, errors.RISK_ERRNOS)
        self.assertTrue(errors.risk_reason(
            {"state": False, "errno": 190044, "error": "转存失败"}))
        self.assertTrue(errors.risk_reason(
            OSError(190044, {"state": False, "errno": 190044, "error": "转存失败"})))

    def test_unknown_errno_classification_excludes_known_business_errors(self):
        self.assertEqual(
            errors.unknown_errno({"state": False, "errno": 654321, "error": "未知错误"}),
            (654321, "未知错误"))
        benign = [
            {"state": False, "errno": 20018, "error": "文件不存在"},          # MISSING_ERRNOS
            {"state": False, "errno": 99, "error": "请重新登录"},              # 鉴权失效
            {"state": False, "errno": 190044, "error": "转存失败"},            # 已知风控码
            {"state": False, "errno": 123456, "error": "分享已取消或过期"},    # 分享失效
            {"state": False, "errno": 990009, "error": "删除操作尚未执行完成，请稍后再试！"},
            {"state": True, "errno": 654321},                                  # 成功回应
            {"state": False, "error": "没有错误码"},
        ]
        for value in benign:
            with self.subTest(value=value):
                self.assertIsNone(errors.unknown_errno(value))

    def _governed(self, store, outcome):
        with mock.patch("reelay.providers.storage.auth115.rate.time.sleep"):
            return store._governed("share", lambda: outcome)

    def test_unknown_errno_fuse_trips_after_repeated_hits(self):
        store = auth115.CredentialStore()
        outcome = {"state": False, "errno": 654321, "error": "未知错误"}
        for _ in range(errors.UNKNOWN_ERRNO_FUSE_COUNT - 1):
            self.assertIs(self._governed(store, outcome), outcome)
            self.assertIsNone(store.cooldown())
        with self.assertRaises(errors.RiskRefused):
            self._governed(store, outcome)
        self.assertIsNotNone(store.cooldown())

    def test_known_business_error_never_fuses(self):
        store = auth115.CredentialStore()
        for outcome in ({"state": False, "errno": 20018, "error": "文件不存在"},
                        {"state": False, "errno": 123456, "error": "分享已取消或过期"},
                        {"state": False, "errno": 20004, "error": "很抱歉，该目录名称已存在。"}):
            for _ in range(errors.UNKNOWN_ERRNO_FUSE_COUNT + 2):
                self.assertIs(self._governed(store, outcome), outcome)
        self.assertIsNone(store.cooldown())

    def test_rate_defaults_lowered_for_dual_process(self):
        self.assertEqual(P115_DEFAULTS["share_qps"], 0.5)
        self.assertEqual(P115_DEFAULTS["cookie_qps"], 1)
        self.assertEqual(P115_DEFAULTS["open_qps"], 2)
        self.assertGreater(P115_DEFAULTS["task_interval_sec"], 0)


if __name__ == "__main__":
    unittest.main()
