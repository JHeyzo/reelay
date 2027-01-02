from reelay.core import release
from reelay.providers.storage.selection import describe_share, share_root_facts


def test_fansub_embedded_chinese():
    st = release.subtitle_status(None, text="[组] 片名 - 01 [1080p][简繁日内封]")
    assert st["status"] == "zh" and "内封字幕" in st["label"]


def test_declared_none_and_unknown_and_zh_audio():
    assert release.subtitle_status(None, text="Movie 2026 RAW 1080p")["status"] == "none"
    assert release.subtitle_status(None, text="Movie 2026 WEB-DL")["status"] == "unknown"
    assert release.subtitle_status({"audio": ["mandarin"]}, text="心诉 WEB-DL")["status"] == "zh_audio"


def test_size_gb_not_chinese_subtitle():
    assert release.from_text("大小 1.38 GB")["subtitles"] == []


def test_external_subtitle_langs_and_status():
    langs = release.external_subtitle_langs(["a.chs.ass", "b.eng.srt", "c.zh.default.srt"])
    assert langs == ["chs", "eng"]
    st = release.subtitle_status(None, external_count=2, external_langs=["eng"])
    assert st["status"] == "foreign" and "外挂字幕" in st["label"]


class _Share:
    def iterdir(self, cid):
        return [
            {"id": "1", "name": "Movie.2026.1080p.mkv", "size": 100, "is_directory": False},
            {"id": "2", "name": "Movie.2026.1080p.chs.ass", "size": 10, "is_directory": False},
            {"id": "3", "name": "Movie.2026.1080p.eng.srt", "size": 10, "is_directory": False},
        ]


class _Parsed:
    media_type = "movie"
    season = None
    episodes = []
    title = "Movie"
    year = 2026
    raw_fields = {}


def test_describe_share_counts_external_subtitles():
    described = describe_share(_Share(), _Parsed())
    assert described["external_subtitles"] == {"count": 2, "langs": ["chs", "eng"]}


def test_share_root_facts_external_and_all_names():
    entries = [
        {"name": "Show S01E01 1080p.mkv", "size": 100},
        {"name": "Show S01E02 简繁内封 1080p.mkv", "size": 100},
        {"name": "Show S01E01.cht.ass", "size": 10},
    ]
    facts = share_root_facts(entries, True)
    assert facts["external_subtitles"] == {"count": 1, "langs": ["cht"]}
    assert "chs" in facts["release"]["subtitles"]
