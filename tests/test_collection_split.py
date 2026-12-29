"""电影合集单文件识别与零重下拆分入库回归测试。"""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from reelay.core import collection_split, tmdb
from reelay.core.bootstrap import open_service
from reelay.core.contracts import ParsedResource, PipelineContext, RawMessage, TaskState


class _MemoryDrive:
    """模拟 115 网盘目录树，验证合集拆分后零重下原地移动与暂存目录延迟清理。"""

    def __init__(self) -> None:
        self._next_id = 10000
        self.nodes: dict[int, dict] = {
            0: {"id": 0, "name": "root", "is_dir": True, "parent_id": 0},
            100: {"id": 100, "name": "电影", "is_dir": True, "parent_id": 0},
            200: {"id": 200, "name": ".reelay-tmp", "is_dir": True, "parent_id": 100},
            300: {"id": 300, "name": ".reelay-hp-pack", "is_dir": True, "parent_id": 200},
        }
        self.deleted: list[int] = []

    def add_file(self, fid: int, parent_id: int, name: str, size: int = 30_000_000_000) -> dict:
        rec = {"id": fid, "name": name, "is_dir": False, "size": size, "sha1": f"SHA{fid}", "parent_id": parent_id}
        self.nodes[fid] = rec
        return rec

    def iterdir(self, cid: int | str) -> list[dict]:
        pid = int(cid)
        if pid not in self.nodes:
            raise FileNotFoundError(f"dir {pid} missing")
        return [dict(v) for v in self.nodes.values() if v["id"] != pid and v["parent_id"] == pid]

    def mkdir(self, parent_id: int | str, name: str) -> int:
        pid = int(parent_id)
        for item in self.iterdir(pid):
            if item["is_dir"] and item["name"] == name:
                return int(item["id"])
        self._next_id += 1
        nid = self._next_id
        self.nodes[nid] = {"id": nid, "name": name, "is_dir": True, "parent_id": pid}
        return nid

    def get_attr(self, fid: int | str) -> dict:
        key = int(fid)
        if key not in self.nodes:
            raise FileNotFoundError(f"file {key} missing")
        return dict(self.nodes[key])

    def rename(self, fid: int | str, new_name: str) -> None:
        self.nodes[int(fid)]["name"] = new_name

    def move(self, fid: int | str, target_cid: int | str) -> None:
        self.nodes[int(fid)]["parent_id"] = int(target_cid)

    def delete(self, ids: list[int | str]) -> None:
        for raw in ids:
            key = int(raw)
            self.deleted.append(key)
            # 递归删除子项，模拟 115 整目录移入回收站
            to_remove = {key}
            changed = True
            while changed:
                changed = False
                for nid, node in list(self.nodes.items()):
                    if nid not in to_remove and node["parent_id"] in to_remove:
                        to_remove.add(nid)
                        changed = True
            for nid in to_remove:
                self.nodes.pop(nid, None)


class _FakeStorage:
    name = "dryrun"

    def __init__(self, drive: _MemoryDrive) -> None:
        self._drive = drive
        self.dropped_tasks: list[str] = []

    def library(self) -> _MemoryDrive:
        return self._drive

    async def list_staged_videos(self, ctx: PipelineContext) -> list[dict]:
        stage = int((ctx.ns("storage").get("manifest") or {})["staging_cid"])
        return [x for x in self._drive.iterdir(stage) if not x["is_dir"] and x["name"].endswith(".mkv")]

    async def drop_cloud_records(self, ctx: PipelineContext) -> None:
        self.dropped_tasks.append(ctx.task_id)


class CollectionFilenameParseTests(unittest.TestCase):
    def test_harry_potter_collection_filenames(self):
        cases = [
            (
                "1.Harry.Potter.and.the.Sorcerer's.Stone.2001.UHD.BluRay.2160p.DTS-X.7.1.HDR.x265.10bit-DreamHD.mkv",
                "Harry Potter and the Sorcerer's Stone",
                2001,
                "2160p",
            ),
            (
                "2.Harry.Potter.and.the.Chamber.of.Secrets.2002.UHD.BluRay.2160p.DTS-X.7.1.HDR.x265.10bit-DreamHD.mkv",
                "Harry Potter and the Chamber of Secrets",
                2002,
                "2160p",
            ),
            (
                "8.Harry.Potter.and.the.Deathly.Hallows.Part.2.2011.UHD.BluRay.2160p.HDR.mkv",
                "Harry Potter and the Deathly Hallows Part 2",
                2011,
                "2160p",
            ),
        ]
        for fname, exp_title, exp_year, exp_res in cases:
            got = collection_split.parse_movie_filename(fname)
            self.assertEqual(got["title"], exp_title)
            self.assertEqual(got["year"], exp_year)
            self.assertEqual(got["resolution"], exp_res)
            self.assertFalse(got["is_extra"])

    def test_titles_containing_years_and_chinese_bilingual(self):
        blade = collection_split.parse_movie_filename("Blade.Runner.2049.2017.2160p.UHD.BluRay.mkv")
        self.assertEqual(blade["title"], "Blade Runner 2049")
        self.assertEqual(blade["year"], 2017)

        odyssey = collection_split.parse_movie_filename("2001.A.Space.Odyssey.1968.1080p.BluRay.mkv")
        self.assertEqual(odyssey["title"], "2001 A Space Odyssey")
        self.assertEqual(odyssey["year"], 1968)

        war = collection_split.parse_movie_filename("1917.2019.2160p.BluRay.mkv")
        self.assertEqual(war["title"], "1917")
        self.assertEqual(war["year"], 2019)

        cn = collection_split.parse_movie_filename("第1部.流浪地球.2019.2160p.WEB-DL.mkv")
        self.assertEqual(cn["title"], "流浪地球")
        self.assertEqual(cn["year"], 2019)

        bilingual = collection_split.parse_movie_filename(
            "哈利波特与魔法石 Harry Potter and the Sorcerer's Stone 2001 2160p.mkv"
        )
        self.assertEqual(bilingual["title"], "哈利波特与魔法石")
        self.assertEqual(bilingual["alt_title"], "Harry Potter and the Sorcerer's Stone")
        self.assertEqual(bilingual["year"], 2001)

        extra = collection_split.parse_movie_filename("Bonus.Featurette.Making.Of.2001.1080p.mkv")
        self.assertTrue(extra["is_extra"])


class CollectionSplitEndToEndTests(unittest.IsolatedAsyncioTestCase):
    async def test_preview_split_and_zero_redownload_organize_with_deferred_stage_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = open_service(Path(tmp))
            try:
                svc.pipeline.cfg["save_dirs"] = {"默认": "100", "电影": "100"}
                svc.pipeline.cfg["defaults"]["save_to"] = "电影"
                svc.pipeline.save_dirs = {"默认": "100", "电影": "100"}

                drive = _MemoryDrive()
                f1 = drive.add_file(
                    501,
                    300,
                    "1.Harry.Potter.and.the.Sorcerer's.Stone.2001.UHD.BluRay.2160p.HDR.x265-DreamHD.mkv",
                    34_000_000_000,
                )
                f2 = drive.add_file(
                    502,
                    300,
                    "2.Harry.Potter.and.the.Chamber.of.Secrets.2002.UHD.BluRay.2160p.HDR.x265-DreamHD.mkv",
                    35_000_000_000,
                )
                drive.add_file(503, 300, "Bonus.Trailer.2001.1080p.mkv", 200_000_000)
                # 暂存目录附带一个非视频杂项，最后一部移走后应随暂存目录一同被安全清理
                drive.nodes[504] = {"id": 504, "name": "poster.jpg", "is_dir": False, "size": 1000, "parent_id": 300}

                fake_storage = _FakeStorage(drive)
                svc.pipeline.services.storage_for = lambda _ctx: fake_storage
                svc.pipeline.reg.get_provider = lambda kind, name: fake_storage if kind == "storage" else None

                # 构造一个历史已卡住的老任务（manual_candidates 里不含 id，必须实盘扫描暂存目录拿真实 id）
                parent = PipelineContext(
                    raw=RawMessage(source="btbtla", msg_id="hp-pack-1", text="哈利·波特与魔法石[共8部合集]"),
                    task_id="parent-hp",
                    save_dir_alias="电影",
                    save_dir_cid="100",
                )
                parent.state = TaskState.NEED_MANUAL
                parent.parsed = ParsedResource(
                    is_media=True,
                    media_type="movie",
                    title="哈利·波特与魔法石",
                    year=2001,
                    resolution="2160p",
                    magnet=[{"name": "HP.Pack", "size": None, "hash": "ab" * 20, "url": "magnet:?xt=urn:btih:" + "ab" * 20}],
                )
                parent.meta = {
                    "storage": {
                        "provider": "dryrun",
                        "phase": "receiving",
                        "manual_selection_needed": True,
                        "manual_candidates": [
                            {"name": f1["name"], "size": f1["size"]},
                            {"name": f2["name"], "size": f2["size"]},
                        ],
                        "manifest": {
                            "cloud_kind": "magnet",
                            "to_cid": 100,
                            "staging_cid": 300,
                            "staging_parent_cid": 200,
                            "files": [],
                            "cloud_tasks": [{"id": "ab" * 20, "name": "HP.Pack"}],
                        },
                    }
                }
                svc.store.save_task(parent, error="115 云下载已完成，但无法自动筛选视频：多个正片文件")

                tmdb_map = {
                    671: {
                        "id": 671,
                        "title": "哈利·波特与魔法石",
                        "original_title": "Harry Potter and the Philosopher's Stone",
                        "year": 2001,
                        "poster_path": "/hp1.jpg",
                        "backdrop_path": "/hp1_bg.jpg",
                        "overview": "魔法石简介",
                        "rating": 7.9,
                        "genre_ids": [12, 14],
                        "origin_country": ["GB", "US"],
                        "languages": ["英语"],
                        "cast": ["丹尼尔·雷德克里夫"],
                        "collection_id": 1241,
                        "collection_name": "哈利·波特（系列）",
                    },
                    672: {
                        "id": 672,
                        "title": "哈利·波特与密室",
                        "original_title": "Harry Potter and the Chamber of Secrets",
                        "year": 2002,
                        "poster_path": "/hp2.jpg",
                        "backdrop_path": "/hp2_bg.jpg",
                        "overview": "密室简介",
                        "rating": 7.7,
                        "genre_ids": [12, 14],
                        "origin_country": ["GB", "US"],
                        "languages": ["英语"],
                        "cast": ["丹尼尔·雷德克里夫"],
                        "collection_id": 1241,
                        "collection_name": "哈利·波特（系列）",
                    },
                }

                def fake_best_match(kind, title, year, *, language, timeout):
                    lower = title.lower()
                    if "sorcerer" in lower or "魔法石" in title:
                        return {"id": 671, "title": "哈利·波特与魔法石", "_kind": "movie", "_score": 0.92}, [
                            {"id": 671, "title": "哈利·波特与魔法石", "year": 2001, "score": 0.92}
                        ]
                    if "chamber" in lower or "密室" in title:
                        return {"id": 672, "title": "哈利·波特与密室", "_kind": "movie", "_score": 0.95}, [
                            {"id": 672, "title": "哈利·波特与密室", "year": 2002, "score": 0.95}
                        ]
                    return None, []

                def fake_snapshot(mid, *, language, timeout):
                    return dict(tmdb_map[int(mid)])

                with (
                    mock.patch.object(tmdb, "api_key", return_value="fake-key"),
                    mock.patch.object(tmdb, "best_match", side_effect=fake_best_match),
                    mock.patch.object(tmdb, "movie_snapshot", side_effect=fake_snapshot),
                ):
                    # 1. 预览识别
                    preview = await svc.preview_split_collection("parent-hp")
                    self.assertEqual(preview["total"], 3)
                    self.assertEqual(preview["matched_count"], 2)
                    by_fname = {item["file_name"]: item for item in preview["items"]}
                    self.assertEqual(by_fname[f1["name"]]["file_id"], "501")
                    self.assertEqual(by_fname[f1["name"]]["title"], "哈利·波特与魔法石")
                    self.assertEqual(by_fname[f1["name"]]["tmdbid"], 671)
                    self.assertTrue(by_fname[f1["name"]]["selected"])
                    self.assertEqual(by_fname[f2["name"]]["title"], "哈利·波特与密室")
                    self.assertEqual(by_fname[f2["name"]]["tmdbid"], 672)
                    self.assertFalse(by_fname["Bonus.Trailer.2001.1080p.mkv"]["selected"])
                    self.assertTrue(by_fname["Bonus.Trailer.2001.1080p.mkv"]["is_extra"])

                    # 2. 单条重查 only_files
                    single = await svc.preview_split_collection(
                        "parent-hp",
                        only_files=[f1["name"]],
                        overrides={f1["name"]: {"title": "哈利·波特与魔法石", "year": 2001}},
                    )
                    self.assertEqual(len(single["items"]), 1)
                    self.assertEqual(single["items"][0]["tmdbid"], 671)

                    # 3. 删除花絮以便后面验证「最后一部移走后暂存目录自动清理」
                    drive.delete([503])

                    # 4. 确认拆分两部正片入库
                    res = await svc.split_collection_files(
                        "parent-hp",
                        [
                            {"file_id": "501", "file_name": f1["name"], "title": "哈利·波特与魔法石", "year": 2001, "tmdbid": 671},
                            {"file_id": "502", "file_name": f2["name"], "title": "哈利·波特与密室", "year": 2002, "tmdbid": 672},
                        ],
                    )
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["created_count"], 2)
                    self.assertEqual(fake_storage.dropped_tasks, ["parent-hp"])

                    # 父任务已收尾为 SKIPPED，不再卡在审片/待人工队列
                    updated_parent = svc.store.get_task("parent-hp")
                    assert updated_parent is not None
                    self.assertEqual(updated_parent.state, TaskState.SKIPPED)
                    self.assertEqual(updated_parent.meta["storage"]["phase"], "split")
                    self.assertNotIn("manual_candidates", updated_parent.meta["storage"])

                    # 5. 逐个执行子任务 STORED → ORGANIZING → DONE（完全不重新下载）
                    child1 = svc.store.get_task(res["children"][0]["task_id"])
                    child2 = svc.store.get_task(res["children"][1]["task_id"])
                    assert child1 is not None and child2 is not None
                    self.assertEqual(child1.state, TaskState.STORED)
                    self.assertEqual(child2.state, TaskState.STORED)

                    await svc.pipeline.execute_save(child1)
                    c1_after = svc.store.get_task(child1.task_id)
                    assert c1_after is not None
                    self.assertEqual(c1_after.state, TaskState.DONE)
                    # 第一部移走后，第 2 部视频仍在暂存目录 300 里，暂存目录绝不能被提前删除！
                    self.assertIn(300, drive.nodes)
                    self.assertIn(502, drive.nodes)

                    await svc.pipeline.execute_save(child2)
                    c2_after = svc.store.get_task(child2.task_id)
                    assert c2_after is not None
                    self.assertEqual(c2_after.state, TaskState.DONE)
                    # 两部都移走后，仅剩 poster.jpg，暂存目录 300 连同空的 .reelay-tmp (200) 自动清理干净！
                    self.assertNotIn(300, drive.nodes)
                    self.assertNotIn(200, drive.nodes)
                    # 两部正片各自被原地移动并重命名保存完好
                    self.assertIn(501, drive.nodes)
                    self.assertIn(502, drive.nodes)
                    self.assertIn("哈利·波特与魔法石", drive.nodes[501]["name"])
                    self.assertIn("哈利·波特与密室", drive.nodes[502]["name"])
            finally:
                svc.store.close()

    async def test_share_collection_failed_task_preview_split_and_single_select(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            cfg_path = data / "config.yaml"
            cfg_path.write_text(
                yaml.safe_dump(
                    {
                        "system": {
                            "save_dirs": {"电影": "100", "默认": "100"},
                            "defaults": {"storage": "p115", "save_to": "默认", "parser": "regex"},
                            "tmdb": {"language": "zh-CN"},
                        },
                        "plugins": {"organizer": {"enabled": True, "layout": "category"}},
                    },
                    allow_unicode=True,
                ),
                encoding="utf-8",
            )
            svc = open_service(data)
            try:
                share_videos = [
                    {"id": "801", "name": "终结者2：审判日 Terminator 2 - Judgment Day (1991) 2160p DTSHD-MA.iso", "size": 70_000_000_000},
                    {"id": "802", "name": "终结者6：黑暗命运 Terminator - Dark Fate (2019) 2160p TrueHD Atmos.iso", "size": 65_000_000_000},
                ]

                class _FakeShareStorage:
                    name = "p115"

                    async def list_share_videos(self, _ctx):
                        return list(share_videos)

                fake_storage = _FakeShareStorage()
                svc.pipeline.services.storage_for = lambda _ctx: fake_storage
                svc.pipeline.reg.get_provider = lambda kind, name: fake_storage if kind == "storage" else None

                parent = PipelineContext(
                    raw=RawMessage(source="@QukanMovie", msg_id="term-1", text="终结者系列电影合集 115分享"),
                    task_id="parent-term",
                    save_dir_alias="电影",
                    save_dir_cid="100",
                )
                parent.state = TaskState.FAILED
                parent.parsed = ParsedResource(
                    is_media=True,
                    media_type="movie",
                    title="终结者系列电影合集",
                    year=1984,
                    resolution="2160p",
                    share_code="sw3termpack",
                    receive_code="abcd",
                )
                svc.store.save_task(parent, error="转存前校验未通过，需人工处理：电影分享包含 2 个正片候选")

                tmdb_map = {
                    280: {"id": 280, "title": "终结者2：审判日", "original_title": "Terminator 2: Judgment Day", "year": 1991, "genre_ids": [28, 878], "origin_country": ["US"]},
                    290859: {"id": 290859, "title": "终结者：黑暗命运", "original_title": "Terminator: Dark Fate", "year": 2019, "genre_ids": [28, 878], "origin_country": ["US"]},
                }

                def fake_best_match(kind, title, year, *, language, timeout):
                    if "2" in title or "审判日" in title:
                        return {"id": 280, "title": "终结者2：审判日", "_kind": "movie", "_score": 0.95}, []
                    if "黑暗命运" in title or "dark fate" in title.lower():
                        return {"id": 290859, "title": "终结者：黑暗命运", "_kind": "movie", "_score": 0.95}, []
                    return None, []

                with (
                    mock.patch.object(tmdb, "api_key", return_value="fake-key"),
                    mock.patch.object(tmdb, "best_match", side_effect=fake_best_match),
                    mock.patch.object(tmdb, "movie_snapshot", side_effect=lambda mid, **kw: dict(tmdb_map[int(mid)])),
                ):
                    preview = await svc.preview_split_collection("parent-term")
                    self.assertEqual(preview["mode"], "share")
                    self.assertEqual(preview["total"], 2)
                    self.assertEqual(preview["matched_count"], 2)

                    res = await svc.split_collection_files(
                        "parent-term",
                        [
                            {"file_id": "801", "file_name": share_videos[0]["name"], "title": "终结者2：审判日", "year": 1991, "tmdbid": 280},
                            {"file_id": "802", "file_name": share_videos[1]["name"], "title": "终结者：黑暗命运", "year": 2019, "tmdbid": 290859},
                        ],
                    )
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["created_count"], 2)
                    updated_parent = svc.store.get_task("parent-term")
                    assert updated_parent is not None
                    self.assertEqual(updated_parent.state, TaskState.SKIPPED)

                    c1 = svc.store.get_task(res["children"][0]["task_id"])
                    c2 = svc.store.get_task(res["children"][1]["task_id"])
                    assert c1 is not None and c2 is not None
                    self.assertEqual(c1.state, TaskState.QUEUED)
                    self.assertEqual(c2.state, TaskState.QUEUED)
                    self.assertEqual((c1.parsed.share_code, c1.parsed.receive_code), ("sw3termpack", "abcd"))
                    self.assertEqual(c1.meta["storage"]["selection_hints"], {"movie_file": share_videos[0]["name"], "user_selected": True})
                    # 两个子任务去重分享键互不碰撞
                    self.assertNotEqual(svc.pipeline._share_dedup_code(c1), svc.pipeline._share_dedup_code(c2))

                # 再测对 FAILED 115 分享直接单选一个文件
                single = PipelineContext(
                    raw=RawMessage(source="@QukanMovie", msg_id="term-2", text="终结者合集"),
                    task_id="single-term",
                    save_dir_alias="电影",
                    save_dir_cid="100",
                )
                single.state = TaskState.FAILED
                single.parsed = ParsedResource(
                    is_media=True, media_type="movie", title="终结者", share_code="sw3term2", receive_code="1234",
                )
                svc.store.save_task(single, error="电影分享包含 2 个正片候选")
                await svc.select_task_file("single-term", share_videos[0]["name"])
                after = svc.store.get_task("single-term")
                assert after is not None
                self.assertEqual(after.state, TaskState.QUEUED)
                self.assertEqual(after.meta["storage"]["selection_hints"], {"movie_file": share_videos[0]["name"], "user_selected": True})
            finally:
                svc.store.close()

    async def test_two_stage_scan_only_cache_and_bdmv_folding(self):
        from reelay.providers.storage.p115 import P115Storage

        # 1. 验证蓝光 BDMV 目录自动折叠：跳过 PLAYLIST/CLIPINF，只取 STREAM 下最大正片并附带父目录名提示
        class _FakeBdmvShare:
            tree = {
                0: [{"id": 10, "name": "Terminator 2 (1991) 2160p", "is_dir": True}],
                10: [
                    {"id": 20, "name": "BDMV", "is_dir": True},
                    {"id": 21, "name": "CERTIFICATE", "is_dir": True},
                ],
                20: [
                    {"id": 30, "name": "STREAM", "is_dir": True},
                    {"id": 31, "name": "PLAYLIST", "is_dir": True},
                ],
                30: [
                    {"id": 40, "name": "00001.m2ts", "size": 500_000_000, "is_dir": False},
                    {"id": 41, "name": "00002.m2ts", "size": 45_000_000_000, "is_dir": False},
                ],
            }

            def iterdir(self, cid):
                if cid in (21, 31):
                    raise AssertionError(f"不应遍历 BDMV 辅助目录 {cid}")
                return list(self.tree.get(cid, []))

        videos, _ = P115Storage._collect_share_media(_FakeBdmvShare())
        self.assertEqual(len(videos), 1)
        self.assertEqual(videos[0]["name"], "00002.m2ts")
        self.assertEqual(videos[0]["hint_name"], "Terminator 2 (1991) 2160p")
        info = collection_split.identify_movie_file(
            videos[0]["name"],
            hint_name=videos[0]["hint_name"],
            skip_tmdb=True,
        )
        self.assertEqual(info["guessed_title"], "Terminator 2")
        self.assertEqual(info["guessed_year"], 1991)

        # 2. 验证两段式预览：scan_only=True 零 TMDB 请求并缓存视频列表，后续分批 only_files 不重复扫 115
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "config.yaml").write_text(
                yaml.safe_dump(
                    {
                        "save_dirs": {"默认": "100", "电影": "100"},
                        "defaults": {"storage": "p115", "save_to": "默认", "parser": "regex"},
                        "tmdb": {"language": "zh-CN"},
                        "plugins": {"organizer": {"enabled": True, "layout": "category"}},
                    },
                    allow_unicode=True,
                ),
                encoding="utf-8",
            )
            svc = open_service(data)
            try:
                share_videos = [
                    {"id": "901", "name": "Terminator.2.1991.2160p.mkv", "size": 20 * 1024**3, "is_dir": False},
                    {"id": "902", "name": "Terminator.2.Trailer.1080p.mkv", "size": 200 * 1024**2, "is_dir": False},
                ]
                list_mock = mock.AsyncMock(return_value=share_videos)

                class _FakeShareStorage:
                    name = "p115"
                    list_share_videos = list_mock

                fake_storage = _FakeShareStorage()
                svc.pipeline.services.storage_for = lambda _ctx: fake_storage
                svc.pipeline.reg.get_provider = lambda kind, name: fake_storage if kind == "storage" else None

                parent = PipelineContext(
                    raw=RawMessage(source="@QukanMovie", msg_id="big-1", text="合集"),
                    task_id="parent-big",
                    save_dir_alias="电影",
                    save_dir_cid="100",
                )
                parent.state = TaskState.FAILED
                parent.parsed = ParsedResource(
                    is_media=True, media_type="movie", title="大合集", share_code="swbigpack", receive_code="1111",
                )
                svc.store.save_task(parent, error="电影分享包含 3 个正片候选")

                tmdb_calls: list[str] = []

                def fake_best_match(_kind, query, _year=None, **_kwargs):
                    tmdb_calls.append(query)
                    return ({"id": 280, "_score": 0.99}, [{"id": 280, "title": "终结者2：审判日", "year": 1991}])

                def fake_snapshot(_mid, **_kwargs):
                    return {"id": 280, "title": "终结者2：审判日", "original_title": "Terminator 2", "year": 1991}

                with (
                    mock.patch.object(tmdb, "api_key", return_value="fake-key"),
                    mock.patch.object(tmdb, "best_match", side_effect=fake_best_match),
                    mock.patch.object(tmdb, "movie_snapshot", side_effect=fake_snapshot),
                ):
                    stage1 = await svc.preview_split_collection("parent-big", scan_only=True)
                    self.assertTrue(stage1["scan_only"])
                    self.assertEqual(stage1["total"], 2)
                    self.assertEqual(stage1["matched_count"], 0)
                    self.assertEqual(tmdb_calls, [])
                    self.assertEqual(list_mock.await_count, 1)

                    stage2 = await svc.preview_split_collection(
                        "parent-big",
                        only_files=["Terminator.2.1991.2160p.mkv", "Terminator.2.Trailer.1080p.mkv"],
                    )
                    # 复用缓存：115 分享只扫了 1 次；花絮 Trailer 跳过 TMDB，只查了正片 1 次
                    self.assertEqual(list_mock.await_count, 1)
                    self.assertEqual(len(tmdb_calls), 1)
                    self.assertEqual(stage2["matched_count"], 1)
            finally:
                svc.store.close()

    async def test_background_split_preview_job_streams_progress_and_reattaches(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "config.yaml").write_text(
                yaml.safe_dump(
                    {
                        "save_dirs": {"默认": "100", "电影": "100"},
                        "defaults": {"storage": "p115", "save_to": "默认", "parser": "regex"},
                        "tmdb": {"language": "zh-CN"},
                        "plugins": {"organizer": {"enabled": True, "layout": "category"}},
                    },
                    allow_unicode=True,
                ),
                encoding="utf-8",
            )
            svc = open_service(data)
            try:
                scan_calls = 0
                gate = asyncio.Event()

                async def fake_list_share_videos(_ctx, *, on_progress=None):
                    nonlocal scan_calls
                    scan_calls += 1
                    if on_progress:
                        on_progress(5, 1)
                    await gate.wait()
                    if on_progress:
                        on_progress(12, 2)
                    return [
                        {"id": "801", "name": "Inception.2010.2160p.mkv", "size": 25 * 1024**3, "is_dir": False},
                        {"id": "802", "name": "Interstellar.2014.2160p.mkv", "size": 30 * 1024**3, "is_dir": False},
                    ]

                class _FakeBgShareStorage:
                    name = "p115"
                    list_share_videos = staticmethod(fake_list_share_videos)

                fake_storage = _FakeBgShareStorage()
                svc.pipeline.services.storage_for = lambda _ctx: fake_storage
                svc.pipeline.reg.get_provider = lambda kind, name: fake_storage if kind == "storage" else None

                parent = PipelineContext(
                    raw=RawMessage(source="@QukanMovie", msg_id="top250-1", text="豆瓣 Top250 合集"),
                    task_id="parent-top250",
                    save_dir_alias="电影",
                    save_dir_cid="100",
                )
                parent.state = TaskState.FAILED
                parent.parsed = ParsedResource(
                    is_media=True, media_type="movie", title="豆瓣 Top250", share_code="swtop250", receive_code="2222",
                )
                svc.store.save_task(parent, error="电影分享包含 250 个正片候选")

                def fake_best_match(_kind, query, _year=None, **_kwargs):
                    if "inception" in query.lower():
                        return ({"id": 27205, "_score": 0.99}, [])
                    if "interstellar" in query.lower():
                        return ({"id": 157336, "_score": 0.99}, [])
                    return ({"id": 999, "_score": 0.99}, [])

                def fake_snapshot(mid, **_kwargs):
                    if mid == 27205:
                        return {"id": 27205, "title": "盗梦空间", "original_title": "Inception", "year": 2010}
                    if mid == 157336:
                        return {"id": 157336, "title": "星际穿越", "original_title": "Interstellar", "year": 2014}
                    return {"id": mid, "title": "手改影片", "original_title": "Manual", "year": 2020}

                with (
                    mock.patch.object(tmdb, "api_key", return_value="fake-key"),
                    mock.patch.object(tmdb, "best_match", side_effect=fake_best_match),
                    mock.patch.object(tmdb, "movie_snapshot", side_effect=fake_snapshot),
                ):
                    # 1) 启动后台任务：立即返回 scanning 状态，不阻塞请求
                    j0 = await svc.start_split_preview_job("parent-top250")
                    self.assertEqual(j0["phase"], "scanning")
                    await asyncio.sleep(0.02)
                    j1 = svc.get_split_preview_job("parent-top250")
                    self.assertEqual(j1["phase"], "scanning")
                    self.assertEqual(j1["scanned_dirs"], 5)
                    self.assertEqual(j1["found_videos"], 1)

                    # 2) 模拟手机切后台断连后重新进入：再次 start 幂等复用运行中的任务，绝不重复扫 115
                    j_reattach = await svc.start_split_preview_job("parent-top250")
                    self.assertEqual(j_reattach["phase"], "scanning")
                    self.assertEqual(scan_calls, 1)

                    # 3) 放行后台扫描，等待后台自动完成 scanning -> matching -> done
                    gate.set()
                    snap = j_reattach
                    for _ in range(50):
                        await asyncio.sleep(0.02)
                        snap = svc.get_split_preview_job("parent-top250")
                        if snap["phase"] == "done":
                            break
                    self.assertEqual(snap["phase"], "done")
                    self.assertEqual(snap["scanned_dirs"], 12)
                    self.assertEqual(snap["total"], 2)
                    self.assertEqual(snap["matched_count"], 2)

                    # 4) 完成后再次进入直接复用缓存结果（不重新扫 115）
                    j_cached = await svc.start_split_preview_job("parent-top250")
                    self.assertEqual(j_cached["phase"], "done")
                    self.assertEqual(scan_calls, 1)

                    # 5) 单文件重查结果应同步写回后台缓存
                    await svc.preview_split_collection(
                        "parent-top250",
                        only_files=["Inception.2010.2160p.mkv"],
                        overrides={"Inception.2010.2160p.mkv": {"tmdbid": 999}},
                    )
                    j_after = svc.get_split_preview_job("parent-top250")
                    inc = next(x for x in j_after["items"] if x["file_name"] == "Inception.2010.2160p.mkv")
                    self.assertEqual(inc["tmdbid"], 999)
                    self.assertEqual(inc["title"], "手改影片")
            finally:
                svc.store.close()


if __name__ == "__main__":
    unittest.main()
