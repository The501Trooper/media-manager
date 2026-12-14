import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_every_package_is_listed_in_pyproject():
    listed = set(tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]["packages"])
    found = {"media_manager"} | {
        f"media_manager.{p.parent.name}" for p in (ROOT / "media_manager").glob("*/__init__.py")}
    assert found <= listed, sorted(found - listed)
