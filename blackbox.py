# Notes that survive a restart, a freeze or a power cut: what the board was
# about to do. Each line is written to the flash before the step it names, so
# the last line tells how far the board got. Read with the "blackbox" command.

import os
import time

NAME = "blackbox.txt"
OLD = "blackbox.old"
LIMIT = 6000              # bytes, then the file becomes OLD and a new one starts

_boot = 0
_ms = getattr(time, "ticks_ms", None) or (lambda: int(time.time() * 1000))


def start(boot):
    global _boot
    _boot = boot


def note(text):
    """Never raises: a note must not stop the step it describes."""
    try:
        try:
            if os.stat(NAME)[6] > LIMIT:
                try:
                    os.remove(OLD)
                except OSError:
                    pass
                os.rename(NAME, OLD)
        except OSError:
            pass
        with open(NAME, "a") as f:
            f.write("%d %d %s\n" % (_boot, _ms(), text))
    except Exception:
        pass


def read(rows=40):
    """The last rows lines, oldest first, as 'boot ms text'."""
    lines = []
    for name in (OLD, NAME):
        try:
            with open(name) as f:
                for line in f:
                    lines.append(line.rstrip("\n"))
                    if len(lines) > rows:
                        lines.pop(0)
        except OSError:
            pass
    return lines


def clear():
    for name in (OLD, NAME):
        try:
            os.remove(name)
        except OSError:
            pass
