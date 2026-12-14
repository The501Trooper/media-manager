from datetime import datetime, timedelta

from media_manager.plex import state as ps

NOW = datetime(2026, 9, 13, 12, 0, 0)


def entry(status, reason=None, video_path=None, last_checked=None, **extra):
    data = {"status": status, "reason": reason, "fail_count": 0}
    if video_path:
        data["video_path"] = video_path
    if last_checked:
        data["last_checked"] = last_checked.isoformat(timespec="seconds")
    data.update(extra)
    return data


def state_with(**videos):
    return {"version": 1, "videos": dict(videos)}


def test_load_missing_returns_empty(tmp_path):
    assert ps.load_state(str(tmp_path / "none.json")) == {"version": 1, "videos": {}}


def test_save_load_round_trip(tmp_path):
    path = str(tmp_path / "state.json")
    state = state_with(abc=entry(ps.ACTIVE, video_path="C\\Season 2026\\é 🎮.mp4"))
    ps.save_state(state, path)
    assert ps.load_state(path) == state
    assert not (tmp_path / "state.json.tmp").exists()


def test_apply_playlist_membership():
    state = state_with(
        stays=entry(ps.ACTIVE, video_path="a.mp4"),
        leaves=entry(ps.ACTIVE, video_path="b.mp4"),
        returns=entry(ps.RECYCLE, video_path="c.mp4"),
        still_gone=entry(ps.RECYCLE, video_path="d.mp4"),
        cleaned=entry(ps.RECYCLE, video_path="missing.mp4"),
        skip_gone=entry(ps.SKIPPED, reason="members_only"),
        fail_gone=entry(ps.FAILED, reason="error: x"),
        skip_here=entry(ps.SKIPPED, reason="upcoming"),
    )
    exists = lambda path: path != "missing.mp4"
    result = ps.apply_playlist_membership(state, ["stays", "returns", "skip_here"], exists)
    videos = state["videos"]
    assert videos["stays"]["status"] == ps.ACTIVE
    assert videos["leaves"]["status"] == ps.RECYCLE
    assert videos["returns"]["status"] == ps.ACTIVE
    assert videos["still_gone"]["status"] == ps.RECYCLE
    assert videos["skip_here"]["status"] == ps.SKIPPED
    for removed in ("cleaned", "skip_gone", "fail_gone"):
        assert removed not in videos
    assert result["recycled"] == ["leaves"]
    assert result["restored"] == ["returns"]
    assert sorted(result["removed"]) == ["cleaned", "fail_gone", "skip_gone"]


def test_select_downloads():
    state = state_with(
        have=entry(ps.ACTIVE, video_path="have.mp4"),
        lost=entry(ps.ACTIVE, video_path="lost.mp4"),
        lost_recycle=entry(ps.RECYCLE, video_path="lost2.mp4"),
        failed=entry(ps.FAILED, reason="error: boom", last_checked=NOW),
        upcoming=entry(ps.SKIPPED, reason="upcoming", last_checked=NOW),
        live=entry(ps.SKIPPED, reason="live", last_checked=NOW),
        members_recent=entry(ps.SKIPPED, reason="members_only", last_checked=NOW - timedelta(hours=23, minutes=59)),
        members_due=entry(ps.SKIPPED, reason="members_only", last_checked=NOW - timedelta(hours=24)),
        private_unchecked=entry(ps.SKIPPED, reason="private"),
    )
    exists = lambda path: path == "have.mp4"
    playlist = ["new", "have", "lost", "lost_recycle", "failed", "upcoming", "live",
                "members_recent", "members_due", "private_unchecked", "new"]
    assert ps.select_downloads(state, playlist, exists, NOW) == [
        "new", "lost", "lost_recycle", "failed", "upcoming", "live", "members_due", "private_unchecked",
    ]


def test_record_download_resets_failures():
    state = state_with(v1=entry(ps.FAILED, reason="error: x", fail_count=2))
    ps.record_download(
        state, "v1", folder="TechLinked", channel="TechLinked", channel_id="UC1", title="T",
        upload_date="2026-09-13", timestamp=1789300000, duration=540, season=2026, episode=91301,
        video_path="TechLinked\\Season 2026\\x.mp4", now=NOW,
    )
    e = state["videos"]["v1"]
    assert e["status"] == ps.ACTIVE and e["reason"] is None and e["fail_count"] == 0
    assert e["folder"] == "TechLinked" and e["episode"] == 91301 and e["season"] == 2026
    assert e["downloaded_at"] == "2026-09-13T12:00:00" == e["last_checked"]


def test_record_skip_keeps_fail_count():
    state = state_with(v1=entry(ps.FAILED, reason="error: x", fail_count=2))
    ps.record_skip(state, "v1", "upcoming", NOW)
    ps.record_skip(state, "v2", "members_only", NOW)
    assert state["videos"]["v1"]["status"] == ps.SKIPPED
    assert state["videos"]["v1"]["reason"] == "upcoming"
    assert state["videos"]["v1"]["fail_count"] == 2
    assert state["videos"]["v2"] == {"status": ps.SKIPPED, "reason": "members_only", "last_checked": "2026-09-13T12:00:00", "fail_count": 0}


def test_record_failure_counts_and_truncates():
    state = state_with()
    assert ps.record_failure(state, "v1", "x" * 500, NOW) == 1
    assert ps.record_failure(state, "v1", "boom", NOW) == 2
    e = state["videos"]["v1"]
    assert e["status"] == ps.FAILED and e["reason"] == "error: boom"
    ps.record_failure(state, "v2", "y" * 500, NOW)
    assert state["videos"]["v2"]["reason"] == "error: " + "y" * 200


def test_used_episodes_and_count_status():
    state = state_with(
        a=entry(ps.ACTIVE, folder="C", season=2026, episode=91301),
        b=entry(ps.RECYCLE, folder="C", season=2026, episode=91302),
        c=entry(ps.ACTIVE, folder="C", season=2025, episode=91301),
        d=entry(ps.ACTIVE, folder="Other", season=2026, episode=91303),
        e=entry(ps.SKIPPED, reason="upcoming"),
        f=entry(ps.FAILED, reason="error: x"),
    )
    assert ps.used_episodes(state, "C", 2026) == {91301, 91302}
    assert ps.count_status(state, ps.FAILED, ["f", "zzz"]) == 1
    assert ps.count_status(state, ps.ACTIVE, ["a", "b", "c"]) == 2
