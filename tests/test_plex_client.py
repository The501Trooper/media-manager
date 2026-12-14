from itertools import count
from types import SimpleNamespace

from plexapi.exceptions import NotFound

from media_manager.plex import client as pc

_ids = count(1000)


def episode(video_id, name="Title"):
    path = f"M:\\YouTube\\C\\Season 2026\\C - S2026E091301 - 2026-09-13 - {name} [{video_id}].mp4"
    return SimpleNamespace(
        media=[SimpleNamespace(parts=[SimpleNamespace(file=path)])],
        ratingKey=next(_ids), title=name, calls=[],
        addLabel=None, removeLabel=None,
    )


def labelled_episode(video_id):
    ep = episode(video_id)
    ep.addLabel = lambda label, locked=True: ep.calls.append(("add", label, locked))
    ep.removeLabel = lambda label, locked=True: ep.calls.append(("remove", label, locked))
    return ep


def test_video_id_from_path():
    assert pc.video_id_from_path("M:\\YouTube\\C\\x [mikDGdoFGmw].mp4") == "mikDGdoFGmw"
    assert pc.video_id_from_path("M:\\YouTube\\C\\x [a-_0123456B].webm") == "a-_0123456B"
    assert pc.video_id_from_path("M:\\YouTube\\C\\x [short].mp4") is None
    assert pc.video_id_from_path("M:\\YouTube\\C\\[mikDGdoFGmw] later.mp4") is None
    assert pc.video_id_from_path(None) is None


def test_video_id_of_checks_all_parts():
    item = SimpleNamespace(media=[
        SimpleNamespace(parts=[SimpleNamespace(file="nothing.mp4")]),
        SimpleNamespace(parts=[SimpleNamespace(file="x [mikDGdoFGmw].mp4")]),
    ])
    assert pc.video_id_of(item) == "mikDGdoFGmw"
    assert pc.video_id_of(SimpleNamespace(media=[])) is None


class FakeSection:
    def __init__(self, batches):
        self.batches = list(batches)
        self.updates = 0
        self.search_kwargs = []

    def update(self, path=None):
        self.updates += 1

    def searchEpisodes(self, **kwargs):
        self.search_kwargs.append(kwargs)
        if len(self.batches) > 1:
            return self.batches.pop(0)
        return self.batches[0]


def test_map_episodes_skips_unmatched_and_keeps_first():
    a1, a2, junk = episode("aaaaaaaaaaa"), episode("aaaaaaaaaaa"), SimpleNamespace(media=[])
    assert pc.map_episodes(FakeSection([[a1, junk, a2]])) == {"aaaaaaaaaaa": a1}


def test_scan_and_wait_until_found():
    a, b = episode("aaaaaaaaaaa"), episode("bbbbbbbbbbb")
    section = FakeSection([[], [a], [a, b]])
    sleeps = []
    episodes, missing = pc.scan_and_wait(section, ["aaaaaaaaaaa", "bbbbbbbbbbb"], 600, sleep=sleeps.append, clock=lambda: 0)
    assert section.updates == 1
    assert set(episodes) == {"aaaaaaaaaaa", "bbbbbbbbbbb"} and missing == set()
    assert sleeps == [5, 5]


def test_scan_and_wait_times_out():
    times = iter([0, 0, 700])
    section = FakeSection([[]])
    episodes, missing = pc.scan_and_wait(section, ["aaaaaaaaaaa"], 600, sleep=lambda s: None, clock=lambda: next(times))
    assert episodes == {} and missing == {"aaaaaaaaaaa"}


def test_labelled_ids_uses_label_filter():
    section = FakeSection([[episode("aaaaaaaaaaa")]])
    assert pc.labelled_ids(section, "Recycle") == {"aaaaaaaaaaa"}
    assert section.search_kwargs == [{"filters": {"episode.label": "Recycle"}}]


def test_labelled_ids_unknown_label_is_empty():
    class Missing:
        def searchEpisodes(self, **kwargs):
            raise NotFound("no such label")
    assert pc.labelled_ids(Missing(), "Recycle") == set()


def test_reconcile_labels():
    eps = {vid: labelled_episode(vid) for vid in ("recyclexxxx", "recycledone", "activexxxxx", "activelabel")}
    videos = {
        "recyclexxxx": {"status": "recycle"},
        "recycledone": {"status": "recycle"},
        "activexxxxx": {"status": "active"},
        "activelabel": {"status": "active"},
        "notinplexxx": {"status": "recycle"},
        "skippedxxxx": {"status": "skipped"},
    }
    added, removed = pc.reconcile_labels(videos, eps, {"recycledone", "activelabel"}, "Recycle")
    assert added == ["recyclexxxx"] and removed == ["activelabel"]
    assert eps["recyclexxxx"].calls == [("add", "Recycle", True)]
    assert eps["activelabel"].calls == [("remove", "Recycle", True)]
    assert eps["recycledone"].calls == [] and eps["activexxxxx"].calls == []


class FakePlaylist:
    def __init__(self, episodes):
        self.entries = [self._as_item(e) for e in episodes]

    @staticmethod
    def _as_item(ep):
        return SimpleNamespace(media=ep.media, ratingKey=ep.ratingKey, title=ep.title, playlistItemID=next(_ids))

    def items(self):
        return list(self.entries)

    def removeItems(self, items):
        for item in items:
            self.entries.remove(item)

    def addItems(self, items):
        self.entries.extend(self._as_item(e) for e in items)

    def moveItem(self, item, after=None):
        self.entries.remove(item)
        self.entries.insert(0 if after is None else self.entries.index(after) + 1, item)

    def order(self):
        return [pc.video_id_of(i) for i in self.entries]


class FakeServer:
    def __init__(self, playlist=None):
        self.playlists = {"Q": playlist} if playlist else {}
        self.created = 0

    def playlist(self, title):
        if title not in self.playlists:
            raise NotFound(title)
        return self.playlists[title]

    def createPlaylist(self, title, items=None):
        self.created += 1
        self.playlists[title] = FakePlaylist(items)
        return self.playlists[title]


IDS = ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc", "ddddddddddd"]


def test_reconcile_playlist_creates_when_missing():
    eps = {vid: episode(vid) for vid in IDS}
    server = FakeServer()
    assert pc.reconcile_playlist(server, "Q", IDS[:3], eps) == 3
    assert server.playlists["Q"].order() == IDS[:3]


def test_reconcile_playlist_missing_and_empty_does_nothing():
    server = FakeServer()
    assert pc.reconcile_playlist(server, "Q", [], {}) == 0
    assert server.created == 0


def test_reconcile_playlist_reorders_adds_removes():
    eps = {vid: episode(vid) for vid in IDS}
    playlist = FakePlaylist([eps["ccccccccccc"], eps["aaaaaaaaaaa"], eps["ddddddddddd"]])
    server = FakeServer(playlist)
    desired = ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"]
    assert pc.reconcile_playlist(server, "Q", desired, eps) > 0
    assert playlist.order() == desired
    assert pc.reconcile_playlist(server, "Q", desired, eps) == 0


class FakeLibrary:
    def __init__(self, refreshing_states):
        self.states = list(refreshing_states)

    def sections(self):
        refreshing = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return [SimpleNamespace(key="4", refreshing=True), SimpleNamespace(key="10", refreshing=refreshing)]


def test_wait_for_scan_until_refresh_finishes():
    server = SimpleNamespace(library=FakeLibrary([True, True, False]))
    sleeps = []
    assert pc.wait_for_scan(server, 10, 600, sleep=sleeps.append, clock=lambda: 0) is True
    assert sleeps == [5, 5, 5]


class FakeShow:
    def __init__(self, title, rating_key, episode_count, added_at=0):
        self.title = title
        self.ratingKey = rating_key
        self.addedAt = added_at
        self._episodes = [object()] * episode_count
        self.merged = None

    def episodes(self):
        return self._episodes

    def merge(self, ratingKeys):
        self.merged = ratingKeys


class ShowsSection:
    def __init__(self, shows):
        self._shows = shows

    def all(self):
        return list(self._shows)


def test_merge_duplicate_shows_keeps_the_largest():
    big = FakeShow("Level1Techs", 243801, 21)
    small = FakeShow("Level1Techs", 244010, 1)
    solo = FakeShow("GameLinked", 243755, 1)
    merged = pc.merge_duplicate_shows(ShowsSection([small, big, solo]))
    assert merged == [("Level1Techs", 2)]
    assert big.merged == [244010]
    assert small.merged is None and solo.merged is None


def test_merge_duplicate_shows_tie_breaks_on_oldest():
    older = FakeShow("ShortCircuit", 900, 3, added_at=10)
    newer = FakeShow("ShortCircuit", 100, 3, added_at=99)
    pc.merge_duplicate_shows(ShowsSection([newer, older]))
    assert older.merged == [100]
    assert newer.merged is None


def test_merge_duplicate_shows_none_to_do():
    assert pc.merge_duplicate_shows(ShowsSection([FakeShow("A", 1, 2), FakeShow("B", 2, 3)])) == []


def test_merge_duplicate_shows_failure_is_contained():
    class Broken(FakeShow):
        def merge(self, ratingKeys):
            raise RuntimeError("merge refused")

    keeper = Broken("X", 1, 5)
    other = FakeShow("X", 2, 1)
    good_keeper = FakeShow("Y", 3, 5)
    good_other = FakeShow("Y", 4, 1)
    assert pc.merge_duplicate_shows(ShowsSection([keeper, other, good_keeper, good_other])) == [("Y", 2)]
    assert good_keeper.merged == [4]


def test_wait_for_scan_times_out():
    times = iter([0, 100, 700])
    server = SimpleNamespace(library=FakeLibrary([True]))
    assert pc.wait_for_scan(server, 10, 600, sleep=lambda s: None, clock=lambda: next(times)) is False
