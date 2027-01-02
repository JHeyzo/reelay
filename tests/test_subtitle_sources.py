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
    with secret_store.override(), patch.object(subtitle_sources, "_subhd", return_value={"source":"subhd","count":0}):
        r = subtitle_sources.precheck(ctx())
    assert r["status"] == "no_key" and "未配" in r["label"]


def test_assrt_available():
    fake = {"sub": {"subs": [{"native_name": "佛州中字"}]}}
    with secret_store.override(assrt_token="x"), patch.object(subtitle_sources, "_get_json", return_value=fake), patch.object(subtitle_sources, "_subhd", return_value={"source":"subhd","count":0}):
        r = subtitle_sources.precheck(ctx())
    assert r["status"] == "available" and any(s["count"]==1 for s in r["sources"])
