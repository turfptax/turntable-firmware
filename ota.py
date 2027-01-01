# Updates over Wi-Fi with ugit (https://github.com/turfptax/ugit), with a
# way back.
#
# The program never updates itself while it runs. The "update" command
# writes a small mark file and restarts. Before the program is loaded again,
# boot() sees the mark and lets ugit bring the files from GitHub, after a
# backup. The new version then runs on trial: it is kept once a PC has
# reached it over Wi-Fi. If that does not happen, or it does not start, the
# backup is put back.
#
# Mark file states:
#   requested  an update was asked for (by the command, or after a crash)
#   pulling    the backup is made and ugit is changing files
#   trial      new files are in place and not yet proven
#
# Only json, os and time at the top: the PC tests import this file.

import json
import os
import time

MARK = "update.json"
RESULT = "update_result.txt"
HOLD = "hold.txt"
BACKUP = "/ugit.backup"

# Files ugit must neither change nor delete. ugit adds its own: /ugit.py,
# /config.json, /ugit.backup, /ugit_log.txt, /lib, /sd.
IGNORE = ["/main.py", "/boot.py", "/wifi.json", "/settings.json",
          "/last_error.txt", "/" + MARK, "/" + RESULT, "/" + HOLD,
          "/blackbox.txt", "/blackbox.old",
          "/README.md", "/LICENSE", "/.gitignore", "/.gitattributes"]

TRIAL_MS = 600000        # a new version must be reached within ten minutes
WIFI_WAIT_S = 40
MAX_WAIT_S = 600


def read_mark():
    try:
        with open(MARK) as f:
            mark = json.load(f)
    except (OSError, ValueError):
        return None
    return mark if isinstance(mark, dict) else None


def _write_mark(mark):
    with open(MARK, "w") as f:
        f.write(json.dumps(mark))


def _clear_mark():
    try:
        os.remove(MARK)
    except OSError:
        pass


def _result(text):
    print("ota:", text)
    try:
        with open(RESULT, "w") as f:
            f.write(text[:300])
    except OSError:
        pass


def last_result():
    try:
        with open(RESULT) as f:
            return f.read(300)
    except OSError:
        return None


def _exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def _reset():
    import machine
    time.sleep(1)
    machine.reset()


def _wifi():
    """Join the network from wifi.json. True when connected."""
    import network
    try:
        with open("wifi.json") as f:
            data = json.load(f)
        ssid, password = data["ssid"], data.get("password", "")
    except (OSError, ValueError, KeyError, TypeError):
        return False
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    if not wlan.isconnected():
        wlan.connect(ssid, password)
    for _ in range(WIFI_WAIT_S):
        if wlan.isconnected():
            return True
        time.sleep(1)
    return False


def _put_back(why):
    """Old files back from the backup. True when ugit did it."""
    done = False
    if _exists(BACKUP):
        try:
            import ugit
            done = bool(ugit.restore(list(IGNORE)))
        except Exception as exc:
            why += " (put back failed: %r)" % (exc,)
    _clear_mark()
    _result(("old version put back: " if done else "nothing put back: ") + why)
    return done


def _update(mark):
    wait = mark.get("wait", 0)
    if wait:
        print("ota: waiting %d s before the update" % wait)
        time.sleep(min(int(wait), MAX_WAIT_S))
    crashes = mark.get("crashes", 0)
    if not _wifi():
        _clear_mark()
        _result("no update: no Wi-Fi")
        return
    pulling = False
    try:
        import ugit
        ignore = list(IGNORE)
        found = ugit.check_for_updates(isconnected=True, ignore=ignore)
        count = len(found["new"]) + len(found["changed"]) + len(found["deleted"])
        if not count:
            _clear_mark()
            _result("no update: already the newest version")
            return
        if ugit.backup(ignore) < 0:
            _clear_mark()
            _result("no update: no room for the backup")
            return
        _write_mark({"state": "pulling", "crashes": crashes})
        pulling = True
        log = ugit.pull_all(isconnected=True, ignore=ignore)
        # Ask once more. GitHub can hand out the old text of a file for a
        # few minutes after a push; then the files do not match the list.
        again = ugit.check_for_updates(isconnected=True, ignore=ignore)
        if again["new"] or again["changed"]:
            log.append("%s FAILED: not the newest text yet, try again in "
                       "five minutes" % (again["new"] + again["changed"])[0])
    except Exception as exc:
        if pulling:
            _put_back("update failed: %r" % (exc,))
            _reset()
        _clear_mark()
        _result("no update: %r" % (exc,))
        return
    failed = [row for row in log if "FAILED" in row]
    if failed:
        _put_back("update failed: " + failed[0])
        _reset()
    _write_mark({"state": "trial", "boots": 0, "crashes": crashes})
    _result("on trial: " + log[0])
    _reset()


def boot():
    """Called by main.py before the program is loaded."""
    mark = read_mark()
    if not mark:
        return
    state = mark.get("state")
    if state == "requested":
        _update(mark)
    elif state == "pulling":
        # Power was lost while ugit changed files.
        _put_back("the update was interrupted")
        _reset()
    elif state == "trial":
        if mark.get("boots", 0) >= 1:
            _put_back("the new version was not reached over Wi-Fi")
            _reset()
        mark["boots"] = 1
        _write_mark(mark)
    else:
        _clear_mark()


def crashed(exc):
    """Called by main.py when the program could not start or gave up.
    Does not return: it restarts the board."""
    text = "program stopped: %r" % (exc,)
    mark = read_mark() or {}
    if mark.get("state") == "trial":
        _put_back(text)
        _reset()
    # No trial to undo. Ask GitHub for a newer version at the next start,
    # a little later each time so that a board that keeps failing is quiet.
    crashes = mark.get("crashes", 0) + 1
    _write_mark({"state": "requested", "crashes": crashes,
                 "wait": min(MAX_WAIT_S, 30 * crashes)})
    _result(text + ". Looking for an update at the next start")
    _reset()


# ----- used by the running program -----

def on_trial():
    mark = read_mark()
    return bool(mark) and mark.get("state") == "trial"


def confirm():
    """The new version was reached over Wi-Fi: keep it."""
    _clear_mark()
    try:
        os.remove(BACKUP)
    except OSError:
        pass
    text = last_result() or ""
    if text.startswith("on trial: "):
        _result("updated: " + text[len("on trial: "):])


def request():
    _write_mark({"state": "requested"})


def hold():
    """Next start: do not run the program, leave the REPL free (USB work)."""
    with open(HOLD, "w") as f:
        f.write("1")


def take_hold():
    """True once after hold()."""
    try:
        os.remove(HOLD)
        return True
    except OSError:
        return False


def status():
    mark = read_mark()
    out = {"state": mark.get("state") if mark else "none",
           "result": last_result()}
    try:
        with open("config.json") as f:
            config = json.load(f)
        out["from"] = "%s/%s@%s" % (config.get("user"), config.get("repository"),
                                    config.get("branch", "main"))
    except (OSError, ValueError):
        out["from"] = None
    return out
