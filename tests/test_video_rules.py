import pytest

from media_manager.youtube import rules as video_rules


@pytest.mark.parametrize("availability, live_status, expected", [
    ("subscriber_only", None, "members_only"),
    ("premium_only", None, "restricted"),
    ("needs_auth", None, "restricted"),
    ("private", None, "private"),
    (None, "is_upcoming", "upcoming"),
    (None, "is_live", "live"),
    (None, "post_live", "live"),
    ("public", "not_live", None),
    ("unlisted", "was_live", None),
    (None, None, None),
])
def test_skip_reason(availability, live_status, expected):
    assert video_rules.skip_reason(availability, live_status) == expected


def test_availability_checked_before_live_status():
    assert video_rules.skip_reason("subscriber_only", "is_upcoming") == "members_only"


@pytest.mark.parametrize("message, expected", [
    ("ERROR: [youtube] abc: Private video. Sign in if you've been granted access", "private"),
    ("ERROR: [youtube] 16gtw_cVL-k: This video is available to this channel's members on level: LTT Members Plus (or any higher level). Join this channel to get access to members-only content and other exclusive perks.", "members_only"),
    ("ERROR: [youtube] abc: This live event will begin in 3 hours.", "upcoming"),
    ("ERROR: [youtube] abc: Premieres in 2 hours", "upcoming"),
    ("ERROR: [youtube] abc: Video unavailable. This video has been removed by the uploader", "unavailable"),
    ("ERROR: [youtube] abc: Sign in to confirm your age. This video may be inappropriate for some users.", "age_restricted"),
    ("ERROR: [youtube] abc: This video has been removed for violating YouTube's Community Guidelines", "unavailable"),
    ("ERROR: unable to download video data: HTTP Error 403: Forbidden", None),
])
def test_classify_error(message, expected):
    assert video_rules.classify_error(message) == expected


def test_retry_groups_do_not_overlap():
    assert not (video_rules.RETRY_EVERY_RUN & video_rules.RETRY_DAILY)


def test_is_age_restricted():
    assert video_rules.is_age_restricted({"age_limit": 18})
    assert not video_rules.is_age_restricted({"age_limit": 0})
    assert not video_rules.is_age_restricted({"age_limit": None})
    assert not video_rules.is_age_restricted({})
