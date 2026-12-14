import random

import pytest

from media_manager.plex.playlist_plan import plan


def apply(current, ops):
    items = list(current)
    for op, key, after in ops:
        if op == "remove":
            items.remove(key)
        elif op == "add":
            items.append(key)
        elif op == "move":
            items.remove(key)
            items.insert(0 if after is None else items.index(after) + 1, key)
    return items


def kinds(ops):
    return [op for op, _, _ in ops]


def test_identical_is_noop():
    assert plan(["a", "b", "c"], ["a", "b", "c"]) == []


def test_empty_current_only_adds():
    ops = plan([], ["a", "b", "c"])
    assert kinds(ops) == ["add", "add", "add"]
    assert apply([], ops) == ["a", "b", "c"]


def test_everything_removed():
    ops = plan(["a", "b"], [])
    assert kinds(ops) == ["remove", "remove"]
    assert apply(["a", "b"], ops) == []


def test_move_to_top_uses_none():
    ops = plan(["a", "b", "c"], ["c", "a", "b"])
    assert ops == [("move", "c", None)]


def test_removals_only():
    ops = plan(["a", "x", "b", "#77"], ["a", "b"])
    assert kinds(ops) == ["remove", "remove"]
    assert apply(["a", "x", "b", "#77"], ops) == ["a", "b"]


def test_insert_in_middle():
    ops = plan(["a", "c"], ["a", "b", "c"])
    assert apply(["a", "c"], ops) == ["a", "b", "c"]


@pytest.mark.parametrize("seed", range(200))
def test_random_orders(seed):
    rng = random.Random(seed)
    pool = [f"v{i}" for i in range(12)]
    current = rng.sample(pool, rng.randint(0, 12))
    desired = rng.sample(pool, rng.randint(0, 12))
    ops = plan(current, desired)
    assert apply(current, ops) == desired
    removes = [k for op, k, _ in ops if op == "remove"]
    assert set(removes) == set(current) - set(desired)
