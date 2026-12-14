from pathlib import Path
from types import SimpleNamespace

import pytest

from media_manager import cli
from media_manager.download import jobs

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def write(tmp_path, text):
    path = tmp_path / "jobs.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_resolution_order(tmp_path):
    path = write(tmp_path, """
defaults: {resolution: 720, subs: false, folder: "P:/Out"}
presets:
  hd: {resolution: 1080, subs: true}
items:
  - {name: A, url: "https://a"}
  - {name: B, url: "https://b", preset: hd}
  - {name: C, url: "https://c", preset: hd, resolution: 480}
""")
    a, b, c = jobs.load_jobs(path)
    assert (a["resolution"], a["subs"]) == (720, False)
    assert (b["resolution"], b["subs"]) == (1080, True)
    assert (c["resolution"], c["subs"], c["folder"]) == (480, True, "P:/Out")


@pytest.mark.parametrize("text, message", [
    ("items:\n  - {name: A, url: x, resoluton: 1}\n", "unknown setting"),
    ("items:\n  - {name: A, url: x, preset: nope}\n", "unknown preset"),
    ("items:\n  - {name: A}\n", "needs a url or batch_file"),
    ("defaults: {colour: red}\nitems: []\n", "unknown setting"),
])
def test_load_errors(tmp_path, text, message):
    with pytest.raises(ValueError, match=message):
        jobs.load_jobs(write(tmp_path, text))


def test_notes_are_ignored(tmp_path):
    (job,) = jobs.load_jobs(write(tmp_path, "items:\n  - {name: A, url: x, _note: hello}\n"))
    assert "_note" not in job


def job(**overrides):
    return {**jobs.SETTINGS, "name": "J", "url": "https://u", **overrides}


def test_build_command_video():
    cmd = jobs.build_command(job(folder="P:/Out/", filename="%(title)s.%(ext)s", resolution=720, subs=True,
                                 cookies="./cookies/c.txt", referer="https://r/", archive="A.txt",
                                 break_on_existing=True, extra_args=["--limit-rate", "5M"]))
    assert cmd[len(jobs.YT_DLP):] == [
        "--embed-thumbnail", "--embed-metadata", "--write-subs", "--sub-langs", "en",
        "--referer", "https://r/", "--cookies", "./cookies/c.txt", "-S", "res:720",
        "--break-on-existing", "--limit-rate", "5M", "--download-archive", "data/archives/A.txt",
        "-o", "P:/Out/%(title)s.%(ext)s", "https://u",
    ]


def test_build_command_audio_and_batch():
    cmd = jobs.build_command(job(audio_only=True, audio_format="mp3", resolution=1080, embed_thumbnail=False,
                                 embed_metadata=False, batch_file="lists/B.txt"))
    assert cmd[len(jobs.YT_DLP):] == ["-f", "ba", "--extract-audio", "--audio-format", "mp3",
                                      "-o", "%(title)s.%(ext)s", "-a", "lists/B.txt"]


def test_build_command_format_wins():
    cmd = jobs.build_command(job(format="bv*+ba/b", audio_only=True, embed_thumbnail=False, embed_metadata=False))
    assert cmd[len(jobs.YT_DLP):len(jobs.YT_DLP) + 3] == ["-f", "bv*+ba/b", "--extract-audio"]


def test_select_jobs():
    all_jobs = [job(name="On"), job(name="Off", enabled=False)]
    assert [j["name"] for j in jobs.select_jobs(all_jobs, None)] == ["On"]
    assert [j["name"] for j in jobs.select_jobs(all_jobs, ["off"])] == ["Off"]
    with pytest.raises(ValueError, match="no job named: missing"):
        jobs.select_jobs(all_jobs, ["Missing"])


def test_has_urls(tmp_path):
    path = tmp_path / "b.txt"
    assert not jobs.has_urls(path)
    path.write_text("# comment\n\n; other\n", encoding="utf-8")
    assert not jobs.has_urls(path)
    path.write_text("# comment\nhttps://x\n", encoding="utf-8")
    assert jobs.has_urls(path)


def test_run_jobs_skips_empty_batch_and_reports_failures(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    (tmp_path / "empty.txt").write_text("", encoding="utf-8")
    codes = iter([0, 101, 1])
    ran = []
    monkeypatch.setattr(jobs.subprocess, "run",
                        lambda cmd, cwd: ran.append(cmd[-1]) or SimpleNamespace(returncode=next(codes)))
    failed = jobs.run_jobs([job(name="Empty", batch_file="empty.txt"), job(name="Ok", url="u1"),
                            job(name="Stopped", url="u2"), job(name="Bad", url="u3")])
    assert ran == ["u1", "u2", "u3"]
    assert failed == ["Bad (exit code 1)"]


def test_update_returns_failed_commands(monkeypatch):
    calls = []

    def fake(cmd, cwd):
        calls.append(cmd)
        if len(calls) == 2:
            return SimpleNamespace(returncode=1)
        if len(calls) == 3:
            raise FileNotFoundError("yt-dlp")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(jobs.subprocess, "run", fake)
    failed = jobs.update()
    assert len(calls) == 5
    assert len(failed) == 2
    assert failed[0].endswith("pip install --upgrade yt-dlp: exit 1")
    assert failed[1].endswith(": FileNotFoundError")


def test_update_all_ok(monkeypatch):
    monkeypatch.setattr(jobs.subprocess, "run", lambda cmd, cwd: SimpleNamespace(returncode=0))
    assert jobs.update() == []


def test_cmd_update_alerts_and_fails(monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(cli.jobs, "update", lambda: ["pip install -U pyyaml: exit 1"])
    monkeypatch.setattr(cli, "notify", lambda *a: sent.append(a))
    assert cli.cmd_update(SimpleNamespace()) == 1
    assert sent == [("Error", "Update failed:\n• pip install -U pyyaml: exit 1", "Update")]
    assert "--- WARNING: update: pip install -U pyyaml: exit 1" in capsys.readouterr().out


def test_cmd_update_ok(monkeypatch):
    monkeypatch.setattr(cli.jobs, "update", lambda: [])
    monkeypatch.setattr(cli, "notify", lambda *a: pytest.fail("no alert"))
    assert cli.cmd_update(SimpleNamespace()) == 0


def test_run_loads_before_update(tmp_path, monkeypatch):
    """A broken jobs file must fail before the slow pip/yt-dlp update."""
    monkeypatch.setattr(jobs, "update", lambda: pytest.fail("must not update"))
    args = cli.parse_args(["jobs", str(write(tmp_path, "items:\n  - {name: A}\n"))])
    with pytest.raises(ValueError):
        jobs.run(args)


def test_print_runs_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(jobs, "update", lambda: pytest.fail("must not update"))
    monkeypatch.setattr(jobs.subprocess, "run", lambda *a, **k: pytest.fail("must not run"))
    args = cli.parse_args(["jobs", str(write(tmp_path, "items:\n  - {name: A, url: 'https://a'}\n")), "--print"])
    assert jobs.run(args) == []
    assert "== A" in capsys.readouterr().out


def test_cmd_jobs_alerts_on_failure(monkeypatch):
    sent = []
    monkeypatch.setattr(cli, "notify", lambda kind, message, program: sent.append((kind, message, program)))
    monkeypatch.setattr(cli.jobs, "run", lambda args: ["Bad (exit code 1)"])
    assert cli.cmd_jobs(cli.parse_args(["jobs"])) == 1
    assert sent == [("Error", "1 job(s) failed:\n• Bad (exit code 1)", cli.JOBS_PROGRAM)]


def test_cmd_jobs_unknown_only_name_does_not_alert(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "notify", lambda *a, **k: pytest.fail("must not alert"))
    path = write(tmp_path, "items:\n  - {name: A, url: 'https://a'}\n")
    assert cli.cmd_jobs(cli.parse_args(["jobs", str(path), "--only", "nope"])) == 2


def test_cmd_jobs_bad_file(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(cli, "notify", lambda kind, message, program: sent.append(kind))
    assert cli.cmd_jobs(cli.parse_args(["jobs", str(write(tmp_path, "items:\n  - {name: A}\n"))])) == 2
    assert sent == ["Error"]


@pytest.mark.parametrize("name", ["jobs.example.yaml"])
def test_shipped_job_files_load(name):
    loaded = jobs.load_jobs(CONFIG_DIR / name)
    assert loaded
    for item in loaded:
        jobs.build_command(item)
