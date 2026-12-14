"""Notifications through ntfy (https://ntfy.sh or a self-hosted server), set in settings.yaml "alerts".

Every alert has a type (Error, Warning, Success, Info) that sets its priority and icon, a
program name used as the title, and a message. A failure to send is printed and never
raises: a notification problem must not turn a finished run into a failed one.
"""
import contextlib
import urllib.request

# Set from the "alerts" section of settings.yaml by configure().
SERVER = "https://ntfy.sh"
TOPIC = None
TOKEN = None
ENABLED = True
SEND_SUCCESS = True

# type -> (ntfy priority 1-5, tags). Tags that match an emoji short code show as an icon.
STYLES = {
    "Error": (4, "rotating_light"),
    "Warning": (3, "warning"),
    "Success": (2, "white_check_mark"),
    "Info": (2, "information_source"),
}
# A custom User-Agent is required: Cloudflare returns 403 for Python's default one.
USER_AGENT = "media-manager/1.0"


def configure(alert_settings):
    global SERVER, TOPIC, TOKEN, ENABLED, SEND_SUCCESS
    SERVER = alert_settings["server"]
    TOPIC = alert_settings["topic"]
    TOKEN = alert_settings["token"]
    ENABLED = alert_settings["enabled"]
    SEND_SUCCESS = alert_settings["send_success"]


def build_request(type, message, program):
    priority, tags = STYLES.get(type, STYLES["Info"])
    headers = {
        "Title": f"{program}: {type}",
        "Priority": str(priority),
        "Tags": tags,
        "User-Agent": USER_AGENT,
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    url = SERVER.rstrip("/") + "/" + TOPIC
    return urllib.request.Request(url, data=message.encode("utf-8"), method="POST", headers=headers)


def listing(head, items):
    """`head:` followed by one `• item` line per item: readable on a phone, unlike a `; ` run-on."""
    return head + ":\n" + "\n".join(f"• {item}" for item in items)


_collected = None  # a list while collecting() is active


@contextlib.contextmanager
def collecting():
    """While active, notify() records (type, program, message) in the yielded list and sends nothing."""
    global _collected
    previous, _collected = _collected, []
    try:
        yield _collected
    finally:
        _collected = previous


def send_summary(type, message, program):
    """Send one alert through the normal path (ENABLED / SEND_SUCCESS apply)."""
    notify(type, message, program)


def notify(type, message, program):
    """Send one notification."""
    if _collected is not None:
        _collected.append((type, program, message))
        return
    if not ENABLED or not TOPIC:
        print(f"--- (alerts off) {program} {type}: {message}")
        return
    if type == "Success" and not SEND_SUCCESS:
        return
    try:
        urllib.request.urlopen(build_request(type, message, program), timeout=15).close()
    except Exception as e:
        print(f"--- WARNING: ntfy alert not sent ({e}): {program} {type}: {message}")

