# Puts the parts together and runs the one main loop.

import gc
import json
import os
import select
import sys
import time

import machine

import hw
import net
import blackbox
import ota
import tmc2209
import ttcfg
from proto import Proto
from settings import Settings
from stepper import Motion
from timebase import Clock, RingLog

ERROR_FILE = "last_error.txt"
HEALTH_MS = 1000
MAX_LINE = 1024
MIN_WDT_MS = 3000


class Usb:
    """JSON lines on the REPL's stdin and stdout, without blocking.
    Ctrl-C still raises KeyboardInterrupt."""

    def __init__(self):
        self.poll = select.poll()
        self.poll.register(sys.stdin, select.POLLIN)
        # bytes, so that half a UTF-8 character can never make read() wait
        self.stdin = getattr(sys.stdin, "buffer", sys.stdin)
        self.buffer = b""
        self.active = False   # events go out only after a line has come in

    def lines(self):
        out = []
        for _ in range(MAX_LINE):
            if not self.poll.poll(0):
                break
            char = self.stdin.read(1)
            if not char:
                break
            if isinstance(char, str):
                char = char.encode()
            if char in (b"\r", b"\n"):
                if self.buffer:
                    out.append(self.buffer)
                    self.buffer = b""
                    self.active = True
                    break
            elif len(self.buffer) <= MAX_LINE:
                self.buffer += char
        return out

    def send(self, obj):
        sys.stdout.write(json.dumps(obj) + "\n")


class App:
    def __init__(self):
        hw.require(ttcfg)
        if ttcfg.WDT_MS and ttcfg.WDT_MS < MIN_WDT_MS:
            raise ValueError("WDT_MS must be 0 or at least %d" % MIN_WDT_MS)
        self.reset_cause = hw.reset_cause_name()
        self.wdt = None
        self.settings = Settings()
        self.settings.load()
        self.pins = hw.MotorPins(ttcfg, self.settings.values["invert"])
        # Wi-Fi first: its driver needs a large block of the chip's own memory,
        # and the log buffers below would take that block ("WiFi Out of
        # Memory", seen on a XIAO ESP32S3 on 2026-12-31).
        gc.collect()
        data, self.wifi_error = net.load_wifi()
        self.wifi = net.Wifi(data, time.ticks_ms, time.ticks_diff)
        self._token = data.get("token") if data else None
        self.clock = Clock(time.ticks_us, time.ticks_diff)
        self.log = RingLog(ttcfg.LOG_ROWS)
        self.motion = Motion(self.pins, self.clock, self.log, self.settings.values,
                             ttcfg.TICK_MS, ttcfg.MIN_SPS, ttcfg.SCAN_ROWS)
        uart = machine.UART(ttcfg.UART_ID, baudrate=ttcfg.UART_BAUD,
                            tx=ttcfg.PIN_UART_TX, rx=ttcfg.PIN_UART_RX,
                            timeout=0)
        self.driver = tmc2209.DriverControl(tmc2209.TMC2209(
            uart, ttcfg.TMC_ADDRESS, time.ticks_ms, time.ticks_diff,
            time.sleep_ms))
        self.boot_id = int.from_bytes(os.urandom(3), "big")
        blackbox.start(self.boot_id)
        self.note("start reset=%s" % self.reset_cause)
        self._watch = 0               # health checks still to be noted
        self.last_error = self._read_error()
        self.restart = False
        self.proto = Proto(self)
        self.usb = Usb()
        self.server = None
        self.trial = ota.on_trial()      # a new version, not yet proven
        self._start_ms = time.ticks_ms()
        self._health_ms = time.ticks_ms()
        if self.settings.values["coil_ohm"] is not None:
            # Try the driver now so that status tells the truth. It stays off.
            try:
                self.proto._init_driver()
            except ValueError as exc:
                self.last_error = str(exc)

    # ----- used by proto -----

    def warnings(self):
        out = []
        if not self.pins.counted:
            out.append("no pulse counter: position is time x rate")
        if self.pins.counter_error:
            out.append(self.pins.counter_error)
        if self.settings.load_error:
            out.append(self.settings.load_error)
        if self.settings.values["supply_v"] < 5.5:
            out.append("supply_v below 5.5 V, the TMC2209 minimum on this module")
        return out

    def wifi_status(self):
        out = self.wifi.status()
        if self.wifi_error:
            out["error"] = self.wifi_error
        out["port"] = ttcfg.TCP_PORT
        out["clients"] = len(self.server.clients) if self.server else 0
        return out

    def wifi_set(self, data):
        with open("wifi.json", "w") as f:
            f.write(json.dumps(data))

    def reboot(self):
        self.restart = True

    def note(self, text):
        """A line in the black box, kept over restarts."""
        blackbox.note(text)

    def watch(self, checks=5):
        """Note the next health checks, good ones too (after enable)."""
        self._watch = checks

    def wifi_off(self):
        """Radio off until the next restart, to take its current away."""
        if self.server:
            self.server.drop_all()
        return self.wifi.off()

    def wifi_drop(self):
        """Leave the network on purpose, to try the reconnect."""
        if self.wifi.wlan is None:
            return False
        self.wifi.drop()
        return True

    def reached(self):
        """A PC got an answer over Wi-Fi: a version on trial is kept."""
        if self.trial:
            self.trial = False
            ota.confirm()

    def update_status(self):
        out = ota.status()
        if self.trial:
            left = ota.TRIAL_MS - time.ticks_diff(time.ticks_ms(), self._start_ms)
            out["trial_s_left"] = max(0, left // 1000)
        return out

    def update_request(self):
        ota.request()

    def hold(self):
        ota.hold()

    def fail(self, message):
        """Driver off, keep the text for status, tell everyone."""
        self.last_error = message
        self.pins.off()
        self.note("fault: " + message)
        try:
            with open(ERROR_FILE, "w") as f:
                f.write(message)
        except OSError:
            pass
        self.motion.fault(message)

    def _read_error(self):
        try:
            with open(ERROR_FILE) as f:
                return "from an earlier run: " + f.read(300)
        except OSError:
            return None

    # ----- loop -----

    def _emit(self, obj):
        if self.usb.active:
            self.usb.send(obj)
        if self.server:
            self.server.broadcast(obj)

    def step(self):
        self.motion.service()
        for line in self.usb.lines():
            self.usb.send(self.proto.handle(line, "usb", self.clock.now()))
        self.wifi.service()
        if self.server is None and self.wifi.connected():
            self.server = net.Server(
                ttcfg.TCP_PORT,
                lambda line, t_rx: self.proto.handle(line, "tcp", t_rx),
                self.clock.now, time.ticks_ms, time.ticks_diff,
                self._token, ttcfg.MAX_CLIENTS)
        if self.server:
            if not self.wifi.connected():
                self.server.drop_all()
            self.server.service()
        self.motion.service()
        if time.ticks_diff(time.ticks_ms(), self._health_ms) >= HEALTH_MS:
            self._health_ms = time.ticks_ms()
            if self.motion.enabled:
                found = self.driver.health()
                if self._watch and not found:
                    self._watch -= 1
                    self.note("health ok, motor output on")
                if found:
                    self.fail("driver: " + ", ".join(found))
        while self.motion.events:
            event = self.motion.events.pop(0)
            if event.get("save") and "steps_per_turn" in event:
                try:
                    self.settings.apply(self.settings.checked(
                        {"steps_per_turn": event["steps_per_turn"]}))
                except ValueError as exc:
                    event["save_error"] = str(exc)
            self._emit(event)
        if (self.trial and not self.motion.busy()
                and time.ticks_diff(time.ticks_ms(), self._start_ms) > ota.TRIAL_MS):
            # Nobody reached the new version. At the restart main.py sees
            # the second start of a trial and puts the old files back.
            self.motion.disable()
            self.restart = True
        if self.restart:
            if self.server:
                self.server.service()
            time.sleep_ms(200)
            self.note("restart now")
            machine.reset()

    def run(self):
        errors = 0
        window = time.ticks_ms()
        # Started here, after the slow part of start up. It cannot be stopped.
        if ttcfg.WDT_MS:
            self.wdt = machine.WDT(timeout=ttcfg.WDT_MS)
        try:
            while True:
                if self.wdt:
                    self.wdt.feed()
                try:
                    self.step()
                except Exception as exc:
                    sys.print_exception(exc)
                    if time.ticks_diff(time.ticks_ms(), window) > 10000:
                        errors = 0
                        window = time.ticks_ms()
                    errors += 1
                    self.fail("unhandled: %r" % (exc,))
                    if errors > 10:
                        raise
                time.sleep_ms(1)
        finally:
            # Ctrl-C or a repeated error: leave the motor off.
            self.pins.off()
