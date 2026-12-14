import os
from types import SimpleNamespace

import pytest

from media_manager.plex import recycle as rc

A, B, C, D = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc", "ddddddddddd"


def episode_at(*paths):
    return SimpleNamespace(media=[SimpleNamespace(parts=[SimpleNamespace(file=p) for p in paths])])


def make_video(root, channel, video_id, season=2026, size=10, sidecars=(".nfo", ".jpg")):
    season_dir = os.path.join(root, channel, f"Season {season}")
    os.makedirs(season_dir, exist_ok=True)
    base = os.path.join(season_dir, f"{channel} - S{season}E091301 - {season}-09-13 - Title [{video_id}]")
    with open(base + ".mp4", "wb") as f:
        f.write(b"v" * size)
    for ext in sidecars:
        with open(base + ext, "wb") as f:
            f.write(b"s")
    return base + ".mp4"


def test_select_deletions_requires_label_plex_episode_and_not_active():
    state = {"version": 1, "videos": {A: {"status": "recycle"}, B: {"status": "active"}, D: {"status": "recycle"}}}
    episodes = {A: episode_at("x"), B: episode_at("y"), C: episode_at("z")}
    assert rc.select_deletions({A, B, C, D}, state, episodes) == [A, C]


def test_delete_video_removes_video_and_sidecars_only(tmp_path):
    root = str(tmp_path)
    target = make_video(root, "Chan", A, size=100, sidecars=(".nfo", ".jpg", ".en.srt"))
    neighbour = make_video(root, "Chan", B)
    assert rc.delete_video(A, [target], root) == 103
    neighbour_base = os.path.basename(neighbour)[:-len(".mp4")]
    assert sorted(os.listdir(os.path.dirname(target))) == sorted(neighbour_base + ext for ext in (".mp4", ".nfo", ".jpg"))


def test_delete_video_cleans_sidecars_when_video_already_gone(tmp_path):
    root = str(tmp_path)
    target = make_video(root, "Chan", A)
    os.remove(target)
    assert rc.delete_video(A, [target], root) == 2
    assert os.listdir(os.path.dirname(target)) == []


def test_delete_video_refuses_paths_outside_library(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    outside = make_video(str(tmp_path), "Elsewhere", A)
    with pytest.raises(ValueError, match="refusing"):
        rc.delete_video(A, [outside], str(root))
    assert os.path.exists(outside)


def test_delete_video_refuses_mismatched_id(tmp_path):
    root = str(tmp_path)
    target = make_video(root, "Chan", A)
    with pytest.raises(ValueError, match="refusing"):
        rc.delete_video(B, [target], root)
    assert os.path.exists(target)


def test_remove_empty_folders(tmp_path):
    root = str(tmp_path)
    keep = make_video(root, "Keep", A, season=2026)
    os.makedirs(os.path.join(root, "Keep", "Season 2025"))
    open(os.path.join(root, "Keep", "Season 2025", "leftover.jpg"), "wb").close()
    open(os.path.join(root, "Keep", "poster.jpg"), "wb").close()
    os.makedirs(os.path.join(root, "Gone", "Season 2026"))
    open(os.path.join(root, "Gone", "poster.jpg"), "wb").close()
    open(os.path.join(root, "Gone", "tvshow.nfo"), "wb").close()

    removed = rc.remove_empty_folders(root, ["Keep", "Gone", "Missing"])

    assert sorted(removed) == sorted([os.path.join(root, "Keep", "Season 2025"), os.path.join(root, "Gone")])
    assert os.path.exists(keep)
    assert os.path.exists(os.path.join(root, "Keep", "poster.jpg"))
    assert not os.path.exists(os.path.join(root, "Gone"))


def test_remove_empty_folders_refuses_root_parent_and_hidden(tmp_path):
    root = tmp_path / "lib"
    (root / ".staging").mkdir(parents=True)
    assert rc.remove_empty_folders(str(root), ["", ".", "..", ".staging"]) == []
    assert (root / ".staging").is_dir()
    assert root.is_dir()


def test_delete_recycled(tmp_path):
    root = str(tmp_path)
    solo = make_video(root, "Solo", A)
    shared_gone = make_video(root, "Shared", B, season=2025)
    shared_keep = make_video(root, "Shared", C, season=2026)
    state = {"version": 1, "videos": {A: {"status": "recycle"}, B: {"status": "recycle"}, C: {"status": "active"}}}
    episodes = {A: episode_at(solo), B: episode_at(shared_gone), C: episode_at(shared_keep)}

    deleted, freed, warnings = rc.delete_recycled({A, B, C}, state, episodes, root)

    assert deleted == [A, B] and warnings == []
    assert freed == 2 * (10 + 2)
    assert set(state["videos"]) == {C}
    assert not os.path.exists(os.path.join(root, "Solo"))
    assert not os.path.exists(os.path.join(root, "Shared", "Season 2025"))
    assert os.path.exists(shared_keep)


def test_delete_recycled_failure_keeps_state(tmp_path, monkeypatch):
    root = str(tmp_path)
    path = make_video(root, "Chan", A)
    state = {"version": 1, "videos": {A: {"status": "recycle"}}}

    def locked(video_id, paths, library_root):
        raise PermissionError("file in use")

    monkeypatch.setattr(rc, "delete_video", locked)
    deleted, freed, warnings = rc.delete_recycled({A}, state, {A: episode_at(path)}, root)
    assert (deleted, freed) == ([], 0)
    assert warnings == [f"could not delete {A}: file in use"]
    assert A in state["videos"] and os.path.exists(path)
