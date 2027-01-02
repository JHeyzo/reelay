from types import SimpleNamespace
from unittest.mock import patch

from reelay.core import secret_store, subtitle_sources


def ctx():
    return SimpleNamespace(
        parsed=SimpleNamespace(title="此乃佛州", media_type="tv", season=1, episodes=[1],
                               magnet=[{"name": "Its.Florida.Man.S01E01.1080p.WEB.H264-GRP.mkv"}],
                               ed2k=[], raw_fields={"original_title": "It's Florida, Man.", "tmdbid": 273801}),
        meta={}, raw=SimpleNamespace(text=""))


def test_release_filename_and_queries():
    assert subtitle_sources.release_filename(ctx()).endswith("-GRP.mkv")
    assert subtitle_sources.queries(ctx())[0].startswith("Its.Florida.Man")


def test_no_key_degrades():
    with secret_store.override():
        r = subtitle_sources.precheck(ctx())
    assert r["status"] == "no_key" and "未配置" in r["label"]


def test_external_provider_manual_only_and_available():
    class Manual:
        source_name = "private_manual"
        def subtitle_precheck(self, c):
            return {"count": 2, "download": "manual_verify"}
    class Auto:
        source_name = "private_auto"
        def subtitle_precheck(self, c):
            return {"count": 1, "download": "auto"}
    with secret_store.override():
        r = subtitle_sources.precheck(ctx(), [Manual()])
        assert r["status"] == "manual_only", r
        r = subtitle_sources.precheck(ctx(), [Manual(), Auto()])
        assert r["status"] == "available", r


def test_assrt_available():
    fake = {"sub": {"subs": [{"native_name": "佛州中字"}]}}
    with secret_store.override(assrt_token="x"), patch.object(subtitle_sources, "_get_json", return_value=fake):
        r = subtitle_sources.precheck(ctx())
    assert r["status"] == "available" and any(s["count"]==1 for s in r["sources"])


def test_original_names_recorded_and_stock_backfill():
    from reelay.core import original_names
    c = ctx()
    c.raw.text = "这里可是佛罗里达 S01 1080p\nmagnet:?xt=urn:btih:abc"
    names = original_names.stamp(c)
    assert c.meta["original_names"] == names
    assert names["release_title"].startswith("这里可是佛罗里达")
    assert names["release_filename"].endswith("-GRP.mkv")
    assert names["original_title"] == "It's Florida, Man."
    assert names["manual_query"].startswith("Its.Florida.Man")
    # 存量快照无 meta.original_names 时读时回填
    snap = {"raw_text": "旧发布名 2024", "parsed": {"raw_fields": {}}, "meta": {}}
    assert original_names.for_snapshot(snap)["release_title"] == "旧发布名 2024"


def test_subtitle_fetch_manual_and_mount(tmp_path=None):
    import tempfile
    from pathlib import Path
    from unittest.mock import patch
    from reelay.core import subtitle_fetch
    c = ctx()
    c.meta = {"organize": {"plan": [{"target_dir": "TV/此乃佛州/Season 01",
                                     "target_name": "此乃佛州 - S01E01.mkv"}]}}
    srt = b"1\n00:00:01,000 --> 00:00:02,000\nhi\n\n2\n00:24:00,000 --> 00:24:01,000\nbye\n"
    cand = [{"source": "assrt", "label": "Its.Florida.Man.S01E01.1080p.WEB.H264-GRP",
             "release_name": "Its.Florida.Man.S01E01.1080p.WEB.H264-GRP",
             "language": "zh", "season": 1, "episode": 1, "tmdbid": 273801,
             "download_url": "/x.zip"}]
    with tempfile.TemporaryDirectory() as td:
        strm = Path(td) / "TV/此乃佛州/Season 01/此乃佛州 - S01E01.strm"
        strm.parent.mkdir(parents=True)
        strm.write_text("http://x")
        with patch.object(subtitle_fetch, "candidates", return_value=cand), \
             patch.object(subtitle_fetch, "download_files", return_value=[("x.srt", srt)]):
            r = subtitle_fetch.fetch_for_task(c, strm_dir=td, runtime_sec=1445)
        assert r["status"] == "mounted", r
        assert Path(r["mounted"][0]).name.endswith(".zh.default.srt")
        # 无时长校验不自动挂
        c2 = ctx()
        c2.meta = dict(c.meta)
        with patch.object(subtitle_fetch, "candidates", return_value=cand), \
             patch.object(subtitle_fetch, "download_files", return_value=[("x.srt", srt)]):
            r2 = subtitle_fetch.fetch_for_task(c2, strm_dir=td)
        assert r2["status"] in ("manual", "reject") and not r2["mounted"], r2
