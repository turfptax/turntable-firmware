# Started by MicroPython after boot. Ctrl-C gives the REPL back.
#
# This file is changed over USB only (ota.py tells ugit to leave it alone).
# It is the part that must still work when an update went wrong, so keep it
# small.

from machine import Pin

try:
    import ttcfg
    _EN = ttcfg.PIN_EN
except Exception:
    _EN = 2                   # D1, as wired on 2026-12-31

Pin(_EN, Pin.OUT, value=1)    # driver off before anything else


def _failed(exc):
    import sys
    sys.print_exception(exc)
    try:
        import ota
        ota.crashed(exc)      # puts a trial version back, then restarts
    except KeyboardInterrupt:
        raise
    except Exception as again:
        # ota.py itself is broken. Once, try ugit's backup directly.
        sys.print_exception(again)
        import os
        names = os.listdir("/")
        if "ugit.backup" in names and "last_resort.txt" not in names:
            try:
                with open("last_resort.txt", "w") as f:
                    f.write("1")
                import machine
                import ugit
                if ugit.restore():
                    machine.reset()
            except Exception as last:
                sys.print_exception(last)
    print("main: stopped. Use USB to repair.")


def _note(text):
    try:
        import blackbox
        blackbox.note(text)
    except Exception:
        pass


def _start():
    import ota
    if ota.take_hold():
        _note("main: held, program not started")
        print("main: held for USB work. Reset to run the program.")
        return None
    _note("main: starting the program")
    ota.boot()                # update or put back, when asked for
    from app import App
    return App()


try:
    _app = _start()
except KeyboardInterrupt:
    raise
except Exception as exc:
    _app = None
    _failed(exc)

if _app is not None:
    try:
        _app.run()
    except KeyboardInterrupt:
        raise
    except Exception as exc:
        _failed(exc)
