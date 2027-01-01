# Stored settings and the current arithmetic. No hardware imports.

import json

try:
    import os
except ImportError:
    import uos as os

# name: (default, kind, lowest, highest)
SPECS = {
    "supply_v": (9.0, "float", 4.75, 28.0),
    "coil_ohm": (None, "float", 5.0, 1000.0),
    "run_ma": (60.0, "float", 1.0, 250.0),
    "hold_ma": (20.0, "float", 0.0, 250.0),
    "microsteps": (16, "usteps", 1, 256),
    "steps_per_turn": (None, "float", 100.0, 100000000.0),
    "max_sps": (4000, "int", 16, 40000),
    "accel_sps2": (4000, "int", 50, 1000000),
    "start_sps": (100, "int", 16, 4000),
    "move_sps": (2000, "int", 16, 40000),
    "home_sps": (400, "int", 16, 8000),
    "max_run_s": (900, "int", 1, 86400),
    "report_hz": (10, "int", 1, 100),
    "idle": ("hold", "idle", None, None),
    "idle_off_s": (2.0, "float", 0.0, 3600.0),
    "invert": (False, "bool", None, None),
    "pwm_grad": (0, "int", 0, 255),
    "allow_no_uart": (False, "bool", None, None),
    "hall_threshold_mv": (100.0, "float", 5.0, 2000.0),
    "hall_polarity": ("either", "polarity", None, None),
    "hall_max_pass_steps": (5000, "int", 50, 10000000),
}

NULLABLE = ("coil_ohm", "steps_per_turn")
USTEPS = (1, 2, 4, 8, 16, 32, 64, 128, 256)


class SettingsError(ValueError):
    pass


def _check(name, value):
    if name not in SPECS:
        raise SettingsError("unknown setting: " + str(name))
    kind, low, high = SPECS[name][1:]
    if value is None:
        if name in NULLABLE:
            return None
        raise SettingsError(name + " cannot be empty")
    if kind == "bool":
        if value is True or value is False:
            return value
        raise SettingsError(name + " must be true or false")
    if kind == "polarity":
        if value in ("either", "positive", "negative"):
            return value
        raise SettingsError('hall_polarity must be "either", "positive" or "negative"')
    if kind == "idle":
        if value in ("hold", "off"):
            return value
        raise SettingsError('idle must be "hold" or "off"')
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SettingsError(name + " must be a number")
    if not (low <= value <= high):
        raise SettingsError("%s must be from %s to %s" % (name, low, high))
    if kind == "float":
        return float(value)
    if value != int(value):
        raise SettingsError(name + " must be a whole number")
    value = int(value)
    if kind == "usteps" and value not in USTEPS:
        raise SettingsError("microsteps must be one of 1,2,4,8,16,32,64,128,256")
    return value


def current_plan(values):
    """Amplitudes and register values for the wanted coil currents.

    In StealthChop voltage mode the peak coil current is about
    supply_v x amplitude / coil_ohm. PWM_OFS (0 to 255) sets the run
    amplitude, IRUN stays 31 (scale 32/32) and IHOLD scales it down.
    """
    ohm = values["coil_ohm"]
    if ohm is None:
        raise SettingsError(
            "coil_ohm is not set. Measure the resistance across one coil pair "
            "with the motor unplugged, then send "
            '{"cmd":"set","key":"coil_ohm","value":<ohms>}')
    volts = values["supply_v"]
    run_ma = values["run_ma"]
    hold_ma = values["hold_ma"]
    if hold_ma > run_ma:
        raise SettingsError("hold_ma must not be above run_ma")
    run_amp = run_ma * ohm / (volts * 1000.0)
    if run_amp > 1.0 + 1e-9:
        raise SettingsError(
            "supply too low for that current: run_ma %s through %s ohm needs "
            "%.0f percent of %s V. Use run_ma %.0f or less, or a higher supply "
            "(several values can be set in one command)"
            % (run_ma, ohm, run_amp * 100.0, volts, volts * 1000.0 // ohm))
    pwm_ofs = min(255, max(1, int(run_amp * 255 + 0.5)))
    ihold = int(32.0 * hold_ma / run_ma + 0.5) - 1
    ihold = min(31, max(0, ihold))
    real_run = pwm_ofs / 255.0
    real_hold = real_run * (ihold + 1) / 32.0
    return {
        "pwm_ofs": pwm_ofs,
        "irun": 31,
        "ihold": ihold,
        "run_amplitude_pct": round(real_run * 100.0, 1),
        "hold_amplitude_pct": round(real_hold * 100.0, 1),
        "run_ma_estimate": round(volts * real_run / ohm * 1000.0, 1),
        "hold_ma_estimate": round(volts * real_hold / ohm * 1000.0, 1),
    }


class Settings:
    def __init__(self, path="settings.json"):
        self.path = path
        self.values = {}
        for name in SPECS:
            self.values[name] = SPECS[name][0]
        self.load_error = None

    def load(self):
        """Read the file. Create it on the first run. Bad entries keep defaults."""
        try:
            with open(self.path) as f:
                stored = json.load(f)
        except OSError:
            self.save()
            return
        except ValueError:
            self.load_error = "settings file is not valid JSON, defaults in use"
            return
        if not isinstance(stored, dict):
            self.load_error = "settings file is not an object, defaults in use"
            return
        for name in stored:
            try:
                self.values[name] = _check(name, stored[name])
            except SettingsError as exc:
                self.load_error = str(exc)

    def save(self):
        temp = self.path + ".tmp"
        with open(temp, "w") as f:
            f.write(json.dumps(self.values))
        try:
            os.rename(temp, self.path)
        except OSError:
            os.remove(self.path)
            os.rename(temp, self.path)

    def checked(self, updates):
        """Return the full set of values after `updates`, or raise."""
        if not isinstance(updates, dict) or not updates:
            raise SettingsError("nothing to set")
        new = dict(self.values)
        for name in updates:
            new[name] = _check(name, updates[name])
        if new["hold_ma"] > new["run_ma"]:
            raise SettingsError("hold_ma must not be above run_ma")
        touched = False
        for name in ("coil_ohm", "supply_v", "run_ma", "hold_ma"):
            if name in updates:
                touched = True
        if touched and new["coil_ohm"] is not None:
            current_plan(new)
        # A new microstep size keeps the same physical turn.
        if ("microsteps" in updates and "steps_per_turn" not in updates
                and new["steps_per_turn"] is not None):
            new["steps_per_turn"] = (new["steps_per_turn"] * new["microsteps"]
                                     / self.values["microsteps"])
        return new

    def apply(self, new):
        self.values.clear()
        self.values.update(new)
        self.save()
