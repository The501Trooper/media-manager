"""`run`: the scheduled job. update -> sort --plex -> podcasts -> download -> convert.

Each step is the existing command with default arguments, under that command's own lock (taken
without waiting: a held lock skips the step). Alerts the steps send are collected instead. At the
end, each step that had errors sends its own Error alert titled "Media Manager - <Step>"; steps
that went fine send nothing, and there is no success alert.
"""
import os
import sys
import traceback
from pathlib import Path

from . import alerts, lock

PROGRAM = "Media Manager"
MAX_MESSAGE = 3500
# (step, argv of the normal run, argv of the --print run or None when the step has no preview)
STEPS = [
    ("update", ["update"], None),
    ("sort", ["sort", "--plex"], None),
    # The converting steps go last so a big batch never holds up the others, and stop starting new
    # files shortly before the next scheduled run (--time-budget; see cli._time_budget).
    ("podcasts", ["podcasts"], ["podcasts", "--print"]),
    ("download", ["download", "--time-budget"], ["download", "--print"]),
    ("convert", ["convert", "--time-budget"], ["convert", "--print"]),
]


def truncate(message):
    """The message, cut to fit one ntfy alert."""
    if len(message) <= MAX_MESSAGE:
        return message
    lines, kept, used = message.splitlines(), [], 0
    for i, line in enumerate(lines):
        if used + len(line) + 1 > MAX_MESSAGE - 40:
            kept.append(f"… (+{len(lines) - i} more lines)")
            break
        kept.append(line)
        used += len(line) + 1
    return "\n".join(kept)


def library_paths():
    """The library folders of the enabled shows; empty when media.yaml cannot be loaded (the
    steps report that themselves)."""
    from . import paths, shows

    try:
        return [s.library_path for s in shows.load(paths.MEDIA).shows if s.enabled]
    except shows.ConfigError:
        return []


def unreachable_roots(libraries):
    """(distinct drive/share roots, missing library folders) of the library folders that are not there.
    Each distinct folder is checked once, however many shows share it."""
    roots, missing = [], []
    for library in dict.fromkeys(str(p) for p in libraries):
        if not os.path.isdir(library):
            missing.append(library)
            root = Path(library).anchor or library
            if root not in roots:
                roots.append(root)
    return roots, missing


def run_all(print_only=False, steps=STEPS, commands=None, acquire=lock.acquire, release=lock.release,
            send=alerts.send_summary, libraries=library_paths):
    """Run every step; returns the exit code (130 on Ctrl+C, else the highest step code)."""
    from . import cli  # imported late: cli imports this module

    commands = cli.COMMANDS if commands is None else commands
    parser = cli.build_parser()
    exit_code = 0
    reports = []  # (title, message): one Error alert each, sent at the end
    roots, missing = unreachable_roots(libraries())
    down = f"{', '.join(roots)} (missing: {', '.join(missing)})" if roots else ""
    if down:
        print(f"--- Library drive unreachable: {down}", flush=True)
        if not print_only:
            exit_code = 1
            reports.append(("Library drive", f"Unreachable: {down}\n"
                            "NAS offline, or run from an elevated window? "
                            "Only update ran."))
    for step, argv, print_argv in steps:
        print(f"\n===== {step} =====", flush=True)
        if down and not print_only and step != "update":
            print(f"--- {step}: skipped, library drive unreachable", flush=True)
            continue
        if print_only:
            if print_argv is None:
                print(f"--- {' '.join(argv)}: skipped in --print", flush=True)
                continue
            argv = print_argv
        handler, lock_path = commands[step]
        handle = None
        if lock_path is not None and not print_only:
            handle = acquire(lock_path)
            if handle is None:
                print(f"--- {step}: another run holds {lock_path.name}; skipped", flush=True)
                continue
        crash = None
        try:
            with alerts.collecting() as collected:
                try:
                    code = handler(parser.parse_args(argv)) or 0
                except Exception as e:
                    traceback.print_exc(file=sys.stdout)
                    code, crash = 1, f"Crashed: {e}"
        except KeyboardInterrupt:
            print("--- Interrupted", flush=True)
            return 130
        finally:
            if handle is not None:
                release(handle)
        problems = [message for type, _, message in collected if type == "Error"]
        if crash:
            problems.append(crash)
        elif code in (1, 2) and not problems:
            problems.append(f"Exited with code {code}; see the newest logs\\run-*.log")
        if problems:
            reports.append((step.capitalize(), "\n\n".join(problems)))
        exit_code = max(exit_code, code)
    if print_only:
        return exit_code
    for title, message in reports:
        send("Error", truncate(message), f"{PROGRAM} - {title}")
    return exit_code
