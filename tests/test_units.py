"""Pure functions at the boundaries: parsing, classification, config, timeline invariants, redaction."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mkb.acquire.export import export_links
from mkb.acquire.gallerydl import parse_dump
from mkb.core.config import load_secrets, load_settings
from mkb.core.errors import (
    POLICY,
    Blocked,
    ConfigError,
    ErrorClass,
    ExtractorBroken,
    IllegalTransition,
    NetworkError,
    PolicyError,
    RateLimited,
    Unavailable,
    UnknownItemError,
    classify,
)
from mkb.core.models import CollectionRef, Discovered, FrameObs, MetaFilter, SceneCut, Segment, posted_from_id
from mkb.core.status import TRANSITIONS, Status, check_transition
from mkb.extract.captions import parse_cues
from mkb.kb.timeline import merge_timeline
from mkb.runtime.progress import redact
from mkb.search.qmd import filter_json

NOW = datetime(2026, 1, 1, tzinfo=UTC)
REF = CollectionRef(kb="kb", source_id="src", source_kind="collection", discovered_via="t")


# ---------------------------------------------------------------- states and errors


def test_every_status_has_transitions_and_illegal_ones_raise() -> None:
    assert set(TRANSITIONS) == set(Status)
    with pytest.raises(IllegalTransition):
        check_transition(Status.PENDING, Status.DONE)  # must pass through processing
    check_transition(Status.PENDING, Status.PROCESSING)


@pytest.mark.parametrize(
    ("message", "cls"),
    [
        ("HTTP Error 429: Too Many Requests", RateLimited),
        ("ERROR: [TikTok] 123: HTTP Error 403: Forbidden", Blocked),
        ("ERROR: Video not available, status code 10204", Unavailable),
        ("This video is private", Unavailable),
        ("Connection reset by peer", NetworkError),
        ("Unsupported URL: https://x", ExtractorBroken),
        ("something odd happened", UnknownItemError),
    ],
)
def test_classify_maps_tool_messages_to_error_classes(message: str, cls: type) -> None:
    assert isinstance(classify(RuntimeError(message)), cls)


def test_policy_covers_every_class_and_rate_limits_trip_the_breaker() -> None:
    assert set(POLICY) == set(ErrorClass)
    assert POLICY[ErrorClass.RATE_LIMITED].trips_breaker and POLICY[ErrorClass.BLOCKED].trips_breaker
    assert POLICY[ErrorClass.RATE_LIMITED].retry_in_stage  # backoff + Retry-After; not a tight loop
    assert not POLICY[ErrorClass.MODEL].retry_in_stage  # 4xx / local failures are not transient
    assert POLICY[ErrorClass.UNAVAILABLE].gone


# ---------------------------------------------------------------- config


def _toml(tmp: Path, body: str) -> Path:
    p = tmp / "mkb.toml"
    p.write_text(body)
    return p


KB = '[kbs.kb]\ntitle = "K"\nsources = [{ id = "col", kind = "collection", url = "https://www.tiktok.com/@a/collection/x-1" }]\n'


def test_defaults_toml_and_env_layering(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = _toml(tmp_path, '[llm]\nsummary = "local"\n' + KB)
    s = load_settings(p)
    assert s.llm.summary == "local" and s.llm.vision == "local" and s.ratelimit.max_downloads_per_run == 300
    monkeypatch.setenv("MKB_LLM__SUMMARY", "openrouter")
    monkeypatch.setenv("MKB_RATELIMIT__MAX_DOWNLOADS_PER_RUN", "7")
    s = load_settings(p)
    assert s.llm.summary == "openrouter" and s.ratelimit.max_downloads_per_run == 7


def test_stt_auto_resolves_by_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    from mkb.core.config import SttCfg

    monkeypatch.setattr("mkb.core.config.sys.platform", "linux")
    assert SttCfg().resolved() == "faster-whisper"
    monkeypatch.setattr("mkb.core.config.sys.platform", "darwin")
    assert SttCfg().resolved() == "mlx"
    assert SttCfg(backend="faster-whisper").resolved() == "faster-whisper"


def test_local_only_forbids_hosted_targets(tmp_path: Path) -> None:
    with pytest.raises(PolicyError):
        load_settings(
            _toml(
                tmp_path,
                '[privacy]\nlocal_only = true\n[llm]\nsummarize = true\nsummary = "openrouter"\n' + KB,
            )
        )
    with pytest.raises(PolicyError):
        load_settings(_toml(tmp_path, '[privacy]\nlocal_only = true\n[llm]\nvision = "openrouter"\n' + KB))
    ok = load_settings(
        _toml(tmp_path, '[privacy]\nlocal_only = true\n[llm]\nsummary = "openrouter"\nwiki = "local"\n' + KB)
    )
    assert ok.llm.summary == "openrouter" and not ok.llm.summarize
    ext = load_settings(
        _toml(tmp_path, '[privacy]\nlocal_only = true\n[llm]\nvision = "external"\nwiki = "external"\n' + KB)
    )
    assert ext.llm.vision == "external" and ext.llm.wiki == "external"


def test_liked_and_saved_sources_need_cookies(tmp_path: Path) -> None:
    body = '[kbs.kb]\ntitle = "K"\nsources = [{ id = "mine", kind = "saved", user = "@me" }]\n'
    with pytest.raises(ConfigError, match="cookies"):
        load_settings(_toml(tmp_path, body))
    ok = load_settings(_toml(tmp_path, '[network]\ncookies_file = "~/c.txt"\n' + body))
    assert ok.network.cookies_file is not None and "~" not in str(ok.network.cookies_file)


def test_unknown_keys_and_bad_values_name_the_key(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="ratelimit"):
        load_settings(_toml(tmp_path, "[ratelimit]\nbreaker_threshold = 0\n" + KB))
    with pytest.raises(ConfigError):
        load_settings(_toml(tmp_path, "[llm]\nvisoin = 'local'\n" + KB))


def test_secrets_come_only_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(
        "MKB_OPENROUTER_API_KEY", "sk-or-v1-" + "abcdef" * 3
    )  # built, so the key scanner stays quiet
    sec = load_secrets()
    assert sec.openrouter_api_key is not None
    assert "abcdef" not in repr(sec) and "abcdef" not in str(sec.openrouter_api_key)


# ---------------------------------------------------------------- source parsers


def test_export_links_reads_favorites_oldest_first_without_duplicates() -> None:
    data = {
        "Activity": {
            "Favorite Videos": {
                "FavoriteVideoList": [
                    {
                        "Date": "2024-05-02 10:00:00",
                        "Link": "https://www.tiktokv.com/share/video/7360000000000000002/",
                    },
                    {
                        "Date": "2024-05-01 10:00:00",
                        "Link": "https://www.tiktokv.com/share/video/7360000000000000001/",
                    },
                    {
                        "Date": "2024-05-03 10:00:00",
                        "Link": "https://www.tiktokv.com/share/video/7360000000000000001/",
                    },
                ]
            },
            "Like List": {
                "ItemFavoriteList": [{"date": "2024-01-01", "link": "https://x/video/7360000000000000009/"}]
            },
        }
    }
    links = export_links(data, ("favorites",))
    assert [link[-20:-1] for link in links] == ["7360000000000000001", "7360000000000000002"]
    assert len(export_links(data, ("favorites", "liked"))) == 3


def test_gallerydl_dump_yields_unique_items_with_metadata() -> None:
    kw = {
        "id": "7360000000000000005",
        "desc": "Leg day #gym",
        "createTime": 1714557600,
        "author": {"uniqueId": "liftlab", "id": "9"},
        "stats": {"playCount": 10, "diggCount": 2},
    }
    msgs = [
        [2, kw],
        [3, "https://v16.tiktokcdn.com/x.mp4", kw],
        [3, "https://v16/y.mp3", kw],
        [6, "https://www.tiktok.com/@a/photo/7360000000000000006", {}],
        ["junk"],
    ]
    items = parse_dump(msgs, lambda pos: REF.model_copy(update={"position": pos}), NOW)
    assert [d.video_id for d in items] == ["7360000000000000005", "7360000000000000006"]
    first = items[0]
    assert first.creator is not None and first.creator.handle == "@liftlab"
    assert first.hashtags == ("gym",) and first.stats is not None and first.stats.likes == 2
    assert items[1].kind == "photo"


def test_ytdlp_entry_parsing_handles_flat_and_full_entries() -> None:
    flat = {"id": "7360000000000000007", "url": "https://www.tiktok.com/@coach/video/7360000000000000007"}
    d = Discovered.from_ytdlp_entry(flat, REF, NOW)
    assert d.key == "tiktok:7360000000000000007" and d.posted_at is None
    full = {**flat, "uploader": "coach", "timestamp": 1714557600, "description": "Hi #A #b", "like_count": 5}
    d = Discovered.from_ytdlp_entry(full, REF, NOW)
    assert d.creator is not None and d.creator.handle == "@coach" and d.hashtags == ("a", "b")


def test_vtt_cues_parse_to_segments() -> None:
    vtt = "WEBVTT\n\n00:00:00.000 --> 00:00:02.500\nHello there\n\n00:00:02.500 --> 00:00:05.000\nGeneral <b>Kenobi</b>\n"
    segs = parse_cues(vtt)
    assert [(s.start_s, s.end_s) for s in segs] == [(0.0, 2.5), (2.5, 5.0)]
    assert segs[1].text == "General Kenobi"


# ---------------------------------------------------------------- timeline (property-based)

times = st.floats(min_value=-5, max_value=200, allow_nan=False)


@given(
    duration=st.floats(min_value=0, max_value=180, allow_nan=False),
    seg_starts=st.lists(times, max_size=12),
    obs=st.lists(st.tuples(times, st.text(min_size=1, max_size=20)), max_size=10),
)
def test_timeline_is_sorted_and_inside_the_video(
    duration: float, seg_starts: list[float], obs: list[tuple[float, str]]
) -> None:
    segs = [
        Segment(start_s=max(t, 0), end_s=max(t, 0) + 2, text=f"line {i}.")
        for i, t in enumerate(sorted(seg_starts))
    ]
    scenes = [SceneCut(index=0, start_s=0, end_s=duration)]
    fobs = [
        FrameObs(t=max(t, 0), scene=0, description=f"d{i}", on_screen_text=(txt,))
        for i, (t, txt) in enumerate(obs)
    ]
    tl = merge_timeline(duration, segs, scenes, fobs)
    ts = [e.t for e in tl.events]
    assert [int(t) for t in ts] == sorted(int(t) for t in ts)  # display order: by second, scene first
    assert all(0 <= e.t <= max(duration, 0) + 0.05 for e in tl.events)
    assert all(e.until is None or e.until >= e.t - 0.05 for e in tl.events)


# ---------------------------------------------------------------- search filter + redaction


def test_filter_json_wraps_multiple_conditions_in_and() -> None:
    one = filter_json((MetaFilter(field="creator", operator="eq", value="@a"),))
    assert one == '{"field": "creator", "operator": "eq", "value": "@a"}'
    two = filter_json(
        (
            MetaFilter(field="creator", operator="eq", value="@a"),
            MetaFilter(field="posted_ym", operator="gte", value=202501),
        )
    )
    assert two is not None and two.startswith('{"operator": "and"')
    assert filter_json(()) is None


def test_redact_masks_keys_and_cookie_values() -> None:
    line = (
        "key "
        + "sk-or-v1-"
        + "0123456789abcdef"
        + " cookie sessionid=abc123def; msToken=zzz Authorization: Bearer x"
    )
    out = redact(line, ["supersecretvalue"])
    assert "0123456789abcdef" not in out and "abc123def" not in out and "zzz" not in out
    assert redact("my supersecretvalue here", ["supersecretvalue"]) == "my *** here"


def test_posted_time_falls_back_to_the_id_timestamp() -> None:
    got = posted_from_id("7710348513128828191")  # live probe: yt-dlp said timestamp 1795205417
    assert got is not None and abs(got.timestamp() - 1795205417) < 60  # id time = creation, ~10 s before post
    assert posted_from_id("123") is None and posted_from_id("abc") is None


def test_audio_only_download_is_a_photo_post() -> None:
    from pathlib import Path

    from mkb.acquire.ytdlp import _photo_post

    assert _photo_post({}, Path("clip.mp3"))
    assert not _photo_post({}, Path("clip.mp4"))
    assert _photo_post({"webpage_url": "https://www.tiktok.com/@x/photo/1"}, Path("clip.mp4"))


def test_filter_segments_marks_boilerplate_and_low_logprob() -> None:
    from mkb.core.models import Segment, SpeechGate
    from mkb.extract.stt import filter_segments

    gate = SpeechGate(speech_s=3.0, windows=((0.0, 3.0),), has_speech=True)
    segs = filter_segments(
        (
            Segment(start_s=0.0, end_s=1.0, text="Thanks for watching", avg_logprob=-0.1),
            Segment(start_s=1.0, end_s=2.0, text="Real speech here", avg_logprob=-0.2),
            Segment(start_s=2.0, end_s=3.0, text="noise", avg_logprob=-1.5),
        ),
        gate,
        3.0,
    )
    assert [s.dropped for s in segs] == ["boilerplate", None, "low_logprob"]


def test_local_toml_overrides_committed_file(tmp_path: Path) -> None:
    p = _toml(tmp_path, '[llm]\nvision = "local"\nwiki = "openrouter"\n' + KB)
    (tmp_path / "mkb.local.toml").write_text('[llm]\nvision = "external"\n')
    s = load_settings(p)
    assert s.llm.vision == "external" and s.llm.wiki == "openrouter"


def test_ytdlp_and_gallerydl_capture_caption_and_bio() -> None:
    from datetime import UTC, datetime

    from mkb.core.models import CollectionRef, Discovered

    ref = CollectionRef(kb="kb", source_id="col", source_kind="collection", discovered_via="test")
    now = datetime(2026, 1, 1, tzinfo=UTC)
    d = Discovered.from_ytdlp_entry(
        {
            "id": "7430000000000000001",
            "webpage_url": "https://www.tiktok.com/@fit/video/7430000000000000001",
            "uploader": "fit",
            "description": "Buy the sheet #haul",
            "signature": "finds daily",
            "bio_link": "https://beacons.ai/fit",
        },
        ref,
        now,
    )
    assert d.caption and "Buy the sheet" in d.caption
    assert d.creator is not None and d.creator.profile_url == "https://www.tiktok.com/@fit"
    assert d.creator.bio == "finds daily" and d.creator.bio_link == "https://beacons.ai/fit"
    g = Discovered.from_gallerydl(
        {
            "id": "7430000000000000001",
            "desc": "carousel caption",
            "author": {"uniqueId": "fit", "signature": "x", "bioLink": {"link": "https://linktr.ee/fit"}},
        },
        ref,
        now,
    )
    assert g.caption == "carousel caption" and g.creator is not None
    assert g.creator.bio == "x" and g.creator.bio_link == "https://linktr.ee/fit"


# ---------------------------------------------------------------- doctor


def test_doctor_stt_is_no_when_the_backend_is_not_importable(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    from mkb.core.config import Secrets, Settings
    from mkb.pipeline.registry import available

    real = importlib.import_module

    def fake(name: str, package: str | None = None) -> object:
        if name in {"faster_whisper", "mlx_audio", "mlx_vlm"}:
            raise ImportError(name)
        return real(name, package)

    monkeypatch.setattr("mkb.pipeline.registry.importlib.import_module", fake)
    s = Settings().model_copy(update={"stt": Settings().stt.model_copy(update={"backend": "faster-whisper"})})
    rows = {r.name: r for r in available(s, Secrets())}
    assert rows["faster_whisper"].ok is False
    assert rows["stt"].ok is False
    assert "uv sync --extra linux" in rows["stt"].detail and "no-sync" in rows["stt"].detail
    s = s.model_copy(update={"llm": s.llm.model_copy(update={"vision": "local"})})
    rows = {r.name: r for r in available(s, Secrets())}
    assert rows["vision"].ok is False
    assert "uv sync --extra mac" in rows["vision"].detail


def test_doctor_stt_is_yes_when_the_backend_imports(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from mkb.core.config import Secrets, Settings
    from mkb.pipeline.registry import available

    def fake(name: str, package: str | None = None) -> object:
        return SimpleNamespace(__version__="1")

    monkeypatch.setattr("mkb.pipeline.registry.importlib.import_module", fake)
    s = Settings().model_copy(update={"stt": Settings().stt.model_copy(update={"backend": "faster-whisper"})})
    rows = {r.name: r for r in available(s, Secrets())}
    assert rows["stt"].ok is True and "not importable" not in rows["stt"].detail
    assert rows["faster_whisper"].ok is True
