# TMC2209 over its one wire UART. Facts from the TMC2209 datasheet rev 1.09,
# sections 4 and 5. See docs/sources.md. No hardware imports.

SYNC = 0x05
MASTER_ADDRESS = 0xFF

GCONF = 0x00
GSTAT = 0x01
IFCNT = 0x02
IOIN = 0x06
IHOLD_IRUN = 0x10
TPOWERDOWN = 0x11
TPWMTHRS = 0x13
CHOPCONF = 0x6C
DRV_STATUS = 0x6F
PWMCONF = 0x70

VERSION = 0x21

# GCONF bits
PDN_DISABLE = 1 << 6
MSTEP_REG_SELECT = 1 << 7
MULTISTEP_FILT = 1 << 8

MRES = {256: 0, 128: 1, 64: 2, 32: 3, 16: 4, 8: 5, 4: 6, 2: 7, 1: 8}

# DRV_STATUS bits that mean the driver shut a bridge off
DRV_BAD = (("overtemperature", 1 << 1), ("short_to_ground_a", 1 << 2),
           ("short_to_ground_b", 1 << 3), ("short_low_side_a", 1 << 4),
           ("short_low_side_b", 1 << 5))


class TmcError(Exception):
    pass


def crc8(data):
    """CRC8, polynomial x^8+x^2+x+1, start value 0, each byte LSB first."""
    crc = 0
    for byte in data:
        for _ in range(8):
            if (crc >> 7) ^ (byte & 1):
                crc = ((crc << 1) ^ 0x07) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
            byte >>= 1
    return crc


def read_request(address, register):
    data = bytes((SYNC, address, register & 0x7F))
    return data + bytes((crc8(data),))


def write_request(address, register, value):
    data = bytes((SYNC, address, (register & 0x7F) | 0x80,
                  (value >> 24) & 0xFF, (value >> 16) & 0xFF,
                  (value >> 8) & 0xFF, value & 0xFF))
    return data + bytes((crc8(data),))


def find_reply(buffer, register):
    """Find a good 8 byte reply in `buffer`. The echo of our own request, which
    the one wire bus sends back to us, is skipped. Returns the value or None."""
    for i in range(0, len(buffer) - 7):
        if (buffer[i] == SYNC and buffer[i + 1] == MASTER_ADDRESS
                and buffer[i + 2] == register
                and crc8(buffer[i:i + 7]) == buffer[i + 7]):
            return ((buffer[i + 3] << 24) | (buffer[i + 4] << 16)
                    | (buffer[i + 5] << 8) | buffer[i + 6])
    return None


def gconf_value():
    # StealthChop (en_SpreadCycle 0), internal reference (I_scale_analog 0).
    return PDN_DISABLE | MSTEP_REG_SELECT | MULTISTEP_FILT


def chopconf_value(microsteps):
    # Reset value 0x10000053 (intpol 1, HSTRT 5, TOFF 3) with our MRES.
    return (1 << 28) | (MRES[microsteps] << 24) | (5 << 4) | 3


def pwmconf_value(pwm_ofs, pwm_grad):
    # PWM_LIM 12, PWM_REG 1, pwm_freq 01, pwm_autograd 0, pwm_autoscale 0.
    return (12 << 28) | (1 << 24) | (1 << 16) | (pwm_grad << 8) | pwm_ofs


def ihold_irun_value(ihold, irun, delay=8):
    return (delay << 16) | (irun << 8) | ihold


class TMC2209:
    def __init__(self, uart, address, ticks_ms, ticks_diff, sleep_ms):
        self.uart = uart
        self.address = address
        self._ms = ticks_ms
        self._diff = ticks_diff
        self._sleep = sleep_ms

    def _drain(self):
        while self.uart.any():
            if not self.uart.read():
                break

    def read(self, register, tries=2):
        for _ in range(tries):
            self._drain()
            self.uart.write(read_request(self.address, register))
            buffer = b""
            start = self._ms()
            while self._diff(self._ms(), start) <= 10:
                if self.uart.any():
                    part = self.uart.read()
                    if part:
                        buffer += part
                        value = find_reply(buffer, register)
                        if value is not None:
                            return value
                else:
                    self._sleep(1)
        raise TmcError("no answer")

    def write(self, register, value):
        self._drain()
        self.uart.write(write_request(self.address, register, value))
        # 8 bytes at 115200 baud take 0.7 ms. Wait so the bus is free again.
        self._sleep(2)

    def init(self, plan, microsteps, pwm_grad):
        """Set the driver up, read everything back, return a report."""
        version = self.read(IOIN) >> 24
        if version != VERSION:
            raise TmcError("unexpected version 0x%02X" % version)
        before = self.read(IFCNT)
        writes = (
            (GCONF, gconf_value()),
            (GSTAT, 0x07),
            (CHOPCONF, chopconf_value(microsteps)),
            (PWMCONF, pwmconf_value(plan["pwm_ofs"], pwm_grad)),
            (IHOLD_IRUN, ihold_irun_value(plan["ihold"], plan["irun"])),
            (TPOWERDOWN, 20),
            (TPWMTHRS, 0),
        )
        for register, value in writes:
            self.write(register, value)
        counted = (self.read(IFCNT) - before) & 0xFF
        if counted != len(writes):
            raise TmcError("driver accepted %d of %d writes"
                           % (counted, len(writes)))
        # IHOLD_IRUN, TPOWERDOWN and TPWMTHRS are write only: IFCNT is their check.
        back = {}
        for name, register, value in (("gconf", GCONF, writes[0][1]),
                                      ("chopconf", CHOPCONF, writes[2][1]),
                                      ("pwmconf", PWMCONF, writes[3][1])):
            got = self.read(register)
            if register == GCONF:
                got &= 0x3FF
            if got != value:
                raise TmcError("%s read back 0x%08X, wrote 0x%08X"
                               % (name, got, value))
            back[name] = "0x%08X" % got
        if self.read(GSTAT) & 1:
            raise TmcError("driver reset flag does not clear")
        back["version"] = "0x%02X" % version
        return back

    def peek(self):
        """Live register values. Writes nothing, clears nothing."""
        out = {}
        for name, register in (("gstat", GSTAT), ("ifcnt", IFCNT),
                               ("ioin", IOIN), ("chopconf", CHOPCONF),
                               ("drv_status", DRV_STATUS)):
            out[name] = "0x%08X" % self.read(register)
        return out

    def problems(self):
        """List of reasons the driver can no longer be trusted."""
        found = []
        gstat = self.read(GSTAT)
        if gstat & 1:
            found.append("driver was reset (supply dropped?)")
        if gstat & 4:
            found.append("charge pump undervoltage")
        status = self.read(DRV_STATUS)
        for name, bit in DRV_BAD:
            if status & bit:
                found.append(name)
        if gstat & 2 and not found:
            found.append("driver error flag")
        return found


class DriverControl:
    """Keeps the state of the driver as reported in status."""

    def __init__(self, tmc):
        self.tmc = tmc
        self.state = "not tried"
        self.detail = None
        self.registers = None

    def ok(self):
        return self.state == "ok"

    def init(self, plan, microsteps, pwm_grad):
        self.registers = None
        self.detail = None
        try:
            self.registers = self.tmc.init(plan, microsteps, pwm_grad)
            self.state = "ok"
        except TmcError as exc:
            self.detail = str(exc)
            self.state = "no answer" if self.detail == "no answer" else "error"
        return self.state

    def health(self):
        if not self.ok():
            return []
        try:
            found = self.tmc.problems()
        except TmcError:
            found = ["driver stopped answering"]
        if found:
            self.state = "error"
            self.detail = ", ".join(found)
        return found

    def peek(self):
        try:
            return self.tmc.peek()
        except TmcError as exc:
            return {"error": str(exc)}

    def report(self):
        out = {"driver": self.state}
        if self.detail:
            out["driver_detail"] = self.detail
        if self.registers:
            out["registers"] = self.registers
        return out
