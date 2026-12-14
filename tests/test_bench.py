import subprocess
from types import SimpleNamespace

from media_manager.convert import bench as bench_module
from media_manager.convert.bench import BenchResult, bench, format_table, parse_vmaf

ENCODERS = {
    "x265": {"input": [], "output": ["-c:v", "libx265"]},
    "qsv": {"input": ["-hwaccel", "qsv"], "output": ["-c:v", "hevc_qsv"]},
}


def test_parse_vmaf():
    assert parse_vmaf("[Parsed_libvmaf_0 @ 0x1] VMAF score: 94.123456\n") == 94.123456
    assert parse_vmaf("no score here") is None


def make_run(calls, fail_for=None, vmaf="VMAF score: 93.5", source_seconds=120.0, clip_seconds=30.0):
    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[0] == "ffprobe":
            length = clip_seconds if cmd[-1].endswith("reference.mp4") else source_seconds
            return SimpleNamespace(returncode=0, stdout=f"{length}\n", stderr="")
        if "-lavfi" in cmd:
            return SimpleNamespace(returncode=0, stdout="", stderr=vmaf)
        dest = cmd[-1]
        if "-c" in cmd and "copy" in cmd:  # reference clip
            open(dest, "wb").write(b"r" * 1000)
        elif fail_for and any(fail_for in part for part in cmd):
            return SimpleNamespace(returncode=1, stdout="", stderr="Cannot load libmfx\n")
        else:
            open(dest, "wb").write(b"e" * 650)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    return run


def test_failed_encoder_reported_others_continue(tmp_path):
    calls = []
    results = bench(tmp_path / "in.mp4", {"qsv": ENCODERS["qsv"], "x265": ENCODERS["x265"]}, 30,
                    run=make_run(calls, fail_for="hevc_qsv"))
    by_name = {r.encoder: r for r in results}
    assert [r.encoder for r in results] == ["qsv", "x265"]
    assert "libmfx" in by_name["qsv"].error and by_name["qsv"].vmaf is None
    assert by_name["x265"].error is None
    assert by_name["x265"].vmaf == 93.5
    assert round(by_name["x265"].size_pct) == 65


def test_clip_cut_from_middle_and_temp_dir_cleaned(tmp_path):
    calls = []
    bench(tmp_path / "in.mp4", {"x265": ENCODERS["x265"]}, 30, run=make_run(calls))
    cut = next(c for c in calls if "copy" in c)
    assert cut[cut.index("-ss") + 1] == "45.0" and cut[cut.index("-t") + 1] == "30"
    assert "-an" in cut and "-sn" in cut  # video only: subtitle streams break the .mp4 reference
    assert cut.index("-sn") < len(cut) - 1
    temp_dir = cut[-1].rsplit("\\", 1)[0] if "\\" in cut[-1] else cut[-1].rsplit("/", 1)[0]
    assert not __import__("os").path.exists(temp_dir)
    assert list(tmp_path.iterdir()) == []


def test_short_source_clip_starts_at_zero_and_speed_uses_real_clip_length(tmp_path, monkeypatch):
    ticks = iter([100.0, 110.0])  # one encode taking 10 s
    monkeypatch.setattr(bench_module.time, "perf_counter", lambda: next(ticks))
    calls = []
    results = bench(tmp_path / "in.mp4", {"x265": ENCODERS["x265"]}, 60,
                    run=make_run(calls, source_seconds=40.0, clip_seconds=20.0))
    cut = next(c for c in calls if "copy" in c)
    assert cut[cut.index("-ss") + 1] == "0.0"
    assert results[0].speed == 2.0  # 20 s clip / 10 s, not 60 / 10


def test_empty_clip_is_an_error_not_a_crash(tmp_path):
    import pytest
    with pytest.raises(RuntimeError, match="empty"):
        bench(tmp_path / "in.mp4", {"x265": ENCODERS["x265"]}, 30, run=make_run([], clip_seconds=0.0))


def test_format_table_shows_error_column():
    text = format_table([BenchResult("x265", 10.0, 3.0, 65.0, 93.5, None),
                         BenchResult("qsv", 0.0, 0.0, 0.0, None, "no device")])
    lines = text.splitlines()
    assert "encoder" in lines[0] and "VMAF" in lines[0] and "error" in lines[0]
    assert "3.0x" in lines[2] and "65%" in lines[2] and "93.50" in lines[2]
    assert "no device" in lines[3]
