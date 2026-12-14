"""Shared rules for which YouTube videos to skip and how to classify yt-dlp failures."""

SKIP_AVAILABILITY = {
    "subscriber_only": "members_only",
    "premium_only": "restricted",
    "needs_auth": "restricted",
    "private": "private",
}

SKIP_LIVE_STATUS = {
    "is_upcoming": "upcoming",
    "is_live": "live",
    "post_live": "live",
}

RETRY_EVERY_RUN = {"upcoming", "live"}
RETRY_DAILY = {"members_only", "restricted", "private", "unavailable", "age_restricted"}

# Checked in order; the first matching substring wins.
ERROR_PATTERNS = [
    ("Private video", "private"),
    ("members-only", "members_only"),
    ("Join this channel", "members_only"),
    ("will begin", "upcoming"),
    ("Premieres in", "upcoming"),
    ("Video unavailable", "unavailable"),
    ("removed for violating", "unavailable"),
    ("account associated with this video has been terminated", "unavailable"),
    ("confirm your age", "age_restricted"),
    ("age-restricted", "age_restricted"),
    ("inappropriate for some users", "age_restricted"),
]


def is_bot_check(message):
    """True for YouTube's "Sign in to confirm you're not a bot" wall. It blocks every video
    for this machine at once, so it says nothing about the video being downloaded."""
    return "not a bot" in message


def skip_reason(availability, live_status):
    """Return why a video must not be downloaded/queued, or None if it is fine."""
    if availability in SKIP_AVAILABILITY:
        return SKIP_AVAILABILITY[availability]
    if live_status in SKIP_LIVE_STATUS:
        return SKIP_LIVE_STATUS[live_status]
    return None


def is_age_restricted(info):
    """True for an 18+ video, which yt-dlp also reports with availability "needs_auth"."""
    return (info.get("age_limit") or 0) >= 18


def classify_error(message):
    """Map a yt-dlp error message to a skip reason, or None for an ordinary failure."""
    for needle, reason in ERROR_PATTERNS:
        if needle in message:
            return reason
    return None
