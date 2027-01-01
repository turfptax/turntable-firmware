# Commands: one line of JSON in, one JSON object out. Same for USB and TCP.
# No hardware imports.

import json

from settings import SettingsError, current_plan
from stepper import MotionError

VERSION = "1.4"
NOT_A_NUMBER = float("inf")


UART_HELP = (
    "enable refused: the TMC2209 did not answer on its UART, so its current "
    "would be set by its potentiometer and not by run_ma. Check: the 1 kOhm "
    "resistor from D2 to PDN_UART, D3 straight to PDN_UART, that you are on "
    "the PDN_UART pin (next to MS2 on the V1.3 schematic), VIO on 3.3 V, and "
    "the motor supply present on VM (9 V). If you have set the potentiometer "
    "by hand on purpose, set allow_no_uart over USB")


class CommandError(Exception):
    pass


def _number(message, name, default=None):
    value = message.get(name, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CommandError(name + " must be a number")
    if value != value or value in (NOT_A_NUMBER, -NOT_A_NUMBER):
        raise CommandError(name + " must be finite")
    if abs(value) > 1e12:
        raise CommandError(name + " is out of range")
    return value


# Commands that change something get a line in the black box before they run.
# Commands that only read are left out so that the notes stay short.
NOTED = ("enable", "disable", "move", "goto", "run", "stop", "home", "scan",
         "zero", "set", "reboot", "hold")
NOTED_ACTIONS = {"update": ("start",), "driver": ("init",),
                 "wifi": ("set", "drop", "off")}


def _noted(name, message):
    if name in NOTED:
        return True
    return message.get("action") in NOTED_ACTIONS.get(name, ())


def _brief(name, message):
    """The fields of a command for the black box. Never a password."""
    if name == "wifi":
        return "action=%s" % (message.get("action"),)
    parts = []
    for key in sorted(message):
        if key not in ("cmd", "id", "token", "password"):
            parts.append("%s=%s" % (key, str(message[key])[:40]))
    return " ".join(parts)


class Proto:
    """`app` provides: motion, settings, driver (DriverControl), clock, log,
    boot_id, last_error, warnings(), wifi_status(), wifi_set(dict), reboot(),
    wifi_drop(), reached(), update_status(), update_request(), hold()."""

    def __init__(self, app):
        self.app = app

    def reply_base(self):
        now = self.app.clock.now()
        return {"ok": True, "t_us": self.app.clock.raw, "t64_us": now}

    def handle(self, line, source, t_rx):
        """line: str or bytes. source: "usb" or "tcp". Never raises."""
        message_id = None
        try:
            try:
                message = json.loads(line)
            except ValueError:
                raise CommandError("not valid JSON")
            if not isinstance(message, dict):
                raise CommandError("command must be a JSON object")
            message_id = message.get("id")
            name = message.get("cmd")
            if not isinstance(name, str):
                raise CommandError('missing "cmd"')
            method = getattr(self, "cmd_" + name, None)
            if method is None:
                raise CommandError("unknown command: " + name[:40])
            if _noted(name, message):
                self.app.note("cmd %s %s" % (name, _brief(name, message)))
            result = method(message, source, t_rx)
            if source == "tcp":
                self.app.reached()     # keeps a new version that is on trial
            out = self.reply_base()
            out["cmd"] = name
            if result:
                out.update(result)
        except (CommandError, MotionError, SettingsError) as exc:
            out = self.reply_base()
            out["ok"] = False
            out["error"] = str(exc)
        except Exception as exc:
            self.app.fail("command failed: %r" % (exc,))
            out = self.reply_base()
            out["ok"] = False
            out["error"] = "internal error, driver off: %r" % (exc,)
        if message_id is not None:
            out["id"] = message_id
        return out

    # ----- helpers -----

    def _per_turn(self):
        per_turn = self.app.settings.values["steps_per_turn"]
        if per_turn is None:
            raise CommandError(
                "steps_per_turn is not set, so angles mean nothing yet. Use "
                "steps and sps, or measure it (see README)")
        return per_turn

    def _speed(self, message, default):
        dps = _number(message, "dps")
        sps = _number(message, "sps")
        if dps is not None and sps is not None:
            raise CommandError("give dps or sps, not both")
        if dps is not None:
            return int(round(abs(dps) * self._per_turn() / 360.0))
        if sps is not None:
            return int(round(abs(sps)))
        return min(default, self.app.settings.values["max_sps"])

    def _idle_only(self):
        if self.app.motion.busy():
            raise CommandError("busy: send stop first")

    def _init_driver(self):
        values = self.app.settings.values
        plan = current_plan(values)
        return self.app.driver.init(plan, values["microsteps"], values["pwm_grad"])

    def _driver_block(self):
        """Why the driver may not be switched on, or None."""
        driver = self.app.driver
        if driver.ok():
            return None
        if driver.state == "no answer":
            if self.app.settings.values["allow_no_uart"]:
                return None
            return UART_HELP
        return "driver setup failed, not enabled: %s" % (
            driver.detail or driver.state)

    def _recheck(self, out):
        """After a new setup: an enabled driver that is not right goes off."""
        block = self._driver_block()
        if block and self.app.motion.enabled:
            self.app.motion.disable()
            out["enabled"] = False
            out["warning"] = block

    def _current(self):
        values = self.app.settings.values
        out = {"label": "estimate: supply_v x amplitude / coil_ohm, peak per coil",
               "applied_by_driver": self.app.driver.ok()}
        try:
            plan = current_plan(values)
        except SettingsError as exc:
            out["error"] = str(exc)
            return out
        for key in ("run_amplitude_pct", "hold_amplitude_pct",
                    "run_ma_estimate", "hold_ma_estimate"):
            out[key] = plan[key]
        return out

    # ----- commands -----

    def cmd_auth(self, message, source, t_rx):
        # The TCP server checks the token. Reaching here means none is needed.
        return None

    def cmd_id(self, message, source, t_rx):
        return {"name": "turntable", "version": VERSION, "boot": self.app.boot_id}

    def cmd_status(self, message, source, t_rx):
        motion = self.app.motion
        values = self.app.settings.values
        per_turn = values["steps_per_turn"]
        sps = motion.signed_sps()
        out = {
            "boot": self.app.boot_id,
            "enabled": motion.enabled,
            "mode": motion.mode if motion.settle_until is None else "settling",
            "steps": motion.position,
            "deg": motion.degrees(),
            "sps": sps,
            "dps": None if per_turn is None else sps * 360.0 / per_turn,
            "steps_per_turn": per_turn,
            "homed": motion.homed,
            "zeroed": motion.zeroed,
            "counted": motion.hw.counted,
            "microsteps": values["microsteps"],
            "current": self._current(),
            "log_rows": self.app.log.count,
            "last_error": self.app.last_error,
            "warnings": list(self.app.warnings()),
            "reset_cause": self.app.reset_cause,
            "allow_no_uart": values["allow_no_uart"],
            "home_mode": motion.hw.home_mode,
        }
        if values["allow_no_uart"]:
            out["warnings"].append(
                "allow_no_uart is on: the driver may run without UART setup. "
                "Then the current is whatever its potentiometer says, run_ma "
                "and hold_ma do nothing, and microsteps come from the MS pins")
        out.update(self.app.driver.report())
        out.pop("registers", None)
        return out

    def cmd_enable(self, message, source, t_rx):
        motion = self.app.motion
        if motion.hw.counter_error:
            raise CommandError("pulse counter failed its test: "
                               + motion.hw.counter_error)
        current_plan(self.app.settings.values)
        if not motion.busy():
            self._init_driver()
        block = self._driver_block()
        if block:
            motion.disable()
            raise CommandError(block)
        values = self.app.settings.values
        self.app.note("motor output on next: run_ma=%s hold_ma=%s"
                      % (values["run_ma"], values["hold_ma"]))
        motion.enable()
        self.app.note("motor output is on")
        self.app.watch()
        out = {"enabled": True, "current": self._current()}
        out.update(self.app.driver.report())
        if not self.app.driver.ok():
            out["warning"] = (
                "plain STEP/DIR mode (allow_no_uart): the current is set by the "
                "potentiometer and microsteps come from the MS pins")
        return out

    def cmd_disable(self, message, source, t_rx):
        self.app.motion.disable()
        return {"enabled": False}

    def cmd_turn(self, message, source, t_rx):
        dps = _number(message, "dps")
        sps = _number(message, "sps")
        if (dps is None) == (sps is None):
            raise CommandError("turn needs dps or sps (signed)")
        if dps is not None:
            sps = dps * self._per_turn() / 360.0
        sps = int(round(sps))
        if sps == 0 and (dps or message.get("sps")):
            raise CommandError("speed rounds to zero")
        self.app.motion.turn(sps)
        return {"target_sps": sps}

    def cmd_move(self, message, source, t_rx):
        deg = _number(message, "deg")
        steps = _number(message, "steps")
        if (deg is None) == (steps is None):
            raise CommandError("move needs deg or steps (signed)")
        if deg is not None:
            steps = deg * self._per_turn() / 360.0
        steps = int(round(steps))
        motion = self.app.motion
        sps = self._speed(message, self.app.settings.values["move_sps"])
        target = motion.position + steps
        motion.move_to(target, sps)
        return {"target_steps": target}

    def cmd_goto(self, message, source, t_rx):
        deg = _number(message, "deg")
        if deg is None:
            raise CommandError("goto needs deg")
        way = message.get("dir", "short")
        if way not in ("cw", "ccw", "short"):
            raise CommandError('dir must be "cw", "ccw" or "short"')
        per_turn = self._per_turn()
        motion = self.app.motion
        if not motion.zeroed:
            raise CommandError("position is unknown: send zero or home first")
        ahead = ((deg % 360.0) - motion.degrees()) % 360.0
        if ahead * per_turn / 360.0 < 0.5 or (360.0 - ahead) * per_turn / 360.0 < 0.5:
            ahead = 0.0
        if way == "ccw" and ahead:
            ahead -= 360.0
        elif way == "short" and ahead > 180.0:
            ahead -= 360.0
        target = motion.position + int(round(ahead * per_turn / 360.0))
        sps = self._speed(message, self.app.settings.values["move_sps"])
        motion.move_to(target, sps, "goto")
        return {"target_steps": target, "delta_deg": ahead}

    def cmd_stop(self, message, source, t_rx):
        self.app.motion.stop()

    def cmd_halt(self, message, source, t_rx):
        self.app.motion.halt()

    def cmd_zero(self, message, source, t_rx):
        self.app.motion.zero()
        return {"steps": 0}

    def _search(self, message, mode):
        way = message.get("dir", "cw")
        if way not in ("cw", "ccw"):
            raise CommandError('dir must be "cw" or "ccw"')
        save = message.get("save", True)
        sps = self._speed(message, self.app.settings.values["home_sps"])
        self.app.motion.search(mode, 1 if way == "cw" else -1, sps, bool(save))
        return {"started": mode}

    def cmd_home(self, message, source, t_rx):
        return self._search(message, "home")

    def cmd_measure(self, message, source, t_rx):
        turns = _number(message, "turns")
        if turns is None:
            return self._search(message, "measure")
        self._idle_only()
        motion = self.app.motion
        if turns <= 0 or not motion.zeroed:
            raise CommandError("send zero, move whole turns, then measure "
                               "with turns above 0")
        per_turn = abs(motion.position) / float(turns)
        settings = self.app.settings
        new = settings.checked({"steps_per_turn": per_turn})
        if message.get("save", True):
            settings.apply(new)
        return {"steps_per_turn": per_turn, "saved": bool(message.get("save", True))}

    def cmd_hall(self, message, source, t_rx):
        motion = self.app.motion
        if motion.hw.home_mode != "analog":
            raise CommandError('hall needs HOME_MODE = "analog" in ttcfg.py')
        reading = motion.hw.hall_read(16)
        baseline = motion.hall_baseline
        return {"mv": round(reading, 1), "baseline_mv": baseline,
                "deviation_mv": None if baseline is None
                else round(reading - baseline, 1),
                "steps": motion.position}

    def cmd_scan(self, message, source, t_rx):
        steps = _number(message, "steps")
        if steps is None:
            raise CommandError("scan needs steps (signed)")
        sps = self._speed(message, self.app.settings.values["home_sps"])
        motion = self.app.motion
        every = motion.scan(int(round(steps)), sps)
        return {"started": "scan", "scan": motion.scan_id, "every_steps": every}

    def cmd_get(self, message, source, t_rx):
        values = self.app.settings.values
        key = message.get("key")
        if key is None:
            return {"values": dict(values)}
        if not isinstance(key, str) or key not in values:
            raise CommandError("unknown setting")
        return {"key": key, "value": values[key]}

    def cmd_set(self, message, source, t_rx):
        updates = message.get("values")
        if updates is None:
            if not isinstance(message.get("key"), str) or "value" not in message:
                raise CommandError("set needs key and value, or values")
            updates = {message["key"]: message["value"]}
        if not isinstance(updates, dict):
            raise CommandError("values must be an object")
        if "allow_no_uart" in updates and source != "usb":
            raise CommandError("allow_no_uart can only be set over USB")
        self._idle_only()
        settings = self.app.settings
        new = settings.checked(updates)
        old_microsteps = settings.values["microsteps"]
        old_invert = settings.values["invert"]
        settings.apply(new)
        motion = self.app.motion
        if new["microsteps"] != old_microsteps or new["invert"] != old_invert:
            motion.zeroed = False
            motion.homed = False
        out = {"values": dict((k, new[k]) for k in updates)}
        driver_keys = ("coil_ohm", "supply_v", "run_ma", "hold_ma",
                       "microsteps", "pwm_grad", "allow_no_uart")
        for key in updates:
            if key in driver_keys and motion.enabled:
                if new["coil_ohm"] is None:
                    motion.disable()
                else:
                    self._init_driver()
                    self._recheck(out)
                out.update(self.app.driver.report())
                out.pop("registers", None)
                break
        return out

    def cmd_log(self, message, source, t_rx):
        since = _number(message, "since", 0)
        limit = _number(message, "limit", 100)
        since = max(0, int(since))
        limit = min(200, max(1, int(limit)))
        kind = message.get("buffer", "motion")
        if kind == "motion":
            log, column = self.app.log, "sps"
        elif kind == "scan":
            log, column = self.app.motion.scan_log, "mv"
        else:
            raise CommandError('buffer must be "motion" or "scan"')
        rows, next_row = log.read(since, limit)
        out = {"rows": rows, "next": next_row, "oldest": log.oldest(),
               "total": log.count, "boot": self.app.boot_id,
               "columns": ["row", "t64_us", "steps", column]}
        if kind == "scan":
            out["scan"] = self.app.motion.scan_id
            out["baseline_mv"] = self.app.motion.hall_baseline
        return out

    def cmd_sync(self, message, source, t_rx):
        return {"echo": message.get("echo"), "t_rx_us": t_rx,
                "boot": self.app.boot_id}

    def cmd_driver(self, message, source, t_rx):
        action = message.get("action", "status")
        out = {}
        if action == "init":
            self._idle_only()
            self._init_driver()
            self._recheck(out)
        elif action == "read":
            # Asks the driver now. ifcnt back at a low number, or gstat bit 0
            # set, means the driver has restarted since the last setup.
            out["live"] = self.app.driver.peek()
        elif action != "status":
            raise CommandError('driver action must be "init", "read" or "status"')
        out.update(self.app.driver.report())
        return out

    def cmd_wifi(self, message, source, t_rx):
        action = message.get("action", "status")
        if action == "status":
            return self.app.wifi_status()
        if action == "off":
            # Radio off until the next restart, to take its current away.
            if source != "usb":
                raise CommandError("wifi off can only be sent over USB")
            return {"off": self.app.wifi_off()}
        if action == "drop":
            # To try the reconnect: leaves the network, joins again by itself.
            if source != "usb":
                raise CommandError("wifi drop can only be sent over USB")
            if not self.app.wifi_drop():
                raise CommandError("Wi-Fi is off")
            return {"dropped": True}
        if action != "set":
            raise CommandError(
                'wifi action must be "status", "set", "drop" or "off"')
        if source != "usb":
            raise CommandError("Wi-Fi credentials can only be set over USB")
        data = {}
        for key in ("ssid", "password", "hostname", "token"):
            value = message.get(key)
            if value is not None:
                if not isinstance(value, str) or len(value) > 64:
                    raise CommandError(key + " must be a string up to 64 characters")
                data[key] = value
        if not data.get("ssid") or "password" not in data:
            raise CommandError("wifi set needs ssid and password")
        self.app.wifi_set(data)
        return {"saved": True, "note": "send reboot to use the new values"}

    def cmd_blackbox(self, message, source, t_rx):
        """Notes kept over restarts. Each line: boot number, ms, text."""
        import blackbox
        action = message.get("action", "read")
        if action == "clear":
            blackbox.clear()
            return {"cleared": True}
        if action != "read":
            raise CommandError('blackbox action must be "read" or "clear"')
        rows = message.get("rows", 40)
        if (not isinstance(rows, int) or isinstance(rows, bool)
                or not 1 <= rows <= 200):
            raise CommandError("rows must be a whole number from 1 to 200")
        return {"boot": self.app.boot_id, "lines": blackbox.read(rows)}

    def cmd_reboot(self, message, source, t_rx):
        self.app.motion.disable()
        self.app.reboot()
        return {"rebooting": True}

    def cmd_update(self, message, source, t_rx):
        """New program files from GitHub with ugit. See ota.py."""
        action = message.get("action", "status")
        if action == "status":
            return self.app.update_status()
        if action != "start":
            raise CommandError('update action must be "status" or "start"')
        self._idle_only()
        self.app.motion.disable()
        self.app.update_request()
        self.app.reboot()
        return {"rebooting": True,
                "note": "the board restarts, fetches the files, restarts "
                        "again and runs them on trial. Ask update status"}

    def cmd_hold(self, message, source, t_rx):
        """Restart without running the program, for work on the REPL."""
        if source != "usb":
            raise CommandError("hold can only be sent over USB")
        self._idle_only()
        self.app.motion.disable()
        self.app.hold()
        self.app.reboot()
        return {"rebooting": True, "note": "the next start stays at the REPL"}
