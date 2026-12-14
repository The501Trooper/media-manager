"""Plan the Plex playlist edits that turn the current order into the desired order."""


def plan(current, desired):
    """Return ("remove"|"add"|"move", key, after_key) ops for two lists of unique keys.

    Removes come first, then adds (appended to the end), then a single greedy pass
    of moves: wherever position i is wrong, move desired[i] to just after
    desired[i-1] (or to the top when after_key is None). Same idea as
    youtube-sorter's sync_to_target.
    """
    desired_set = set(desired)
    ops = []
    working = []
    for key in current:
        if key in desired_set:
            working.append(key)
        else:
            ops.append(("remove", key, None))
    present = set(working)
    for key in desired:
        if key not in present:
            ops.append(("add", key, None))
            working.append(key)
    for index, key in enumerate(desired):
        if working[index] != key:
            working.remove(key)
            working.insert(index, key)
            ops.append(("move", key, desired[index - 1] if index > 0 else None))
    return ops
