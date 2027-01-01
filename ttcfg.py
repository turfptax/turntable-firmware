# Pins and fixed defaults for the turntable controller.
# Defaults are for a Seeed XIAO ESP32S3 (GPIO numbers, not D numbers).
# The ESP32-C3 has no pulse counter. Use an S3 or an S2 for exact counting.

# Wiring as soldered on 2026-12-31. D0 (GPIO 1) is free.
PIN_STEP = 5         # D4
PIN_DIR = 6          # D5
PIN_EN = 2           # D1, low enables the driver
PIN_UART_TX = 3      # D2, through 1 kOhm to PDN_UART
PIN_UART_RX = 4      # D3, straight to PDN_UART
# The wire to the enable leg of the old board's step-up: high gives 5 V for
# the driver. None if the step-up is always on. D6 is also the chip's serial
# output, so the 5 V flickers for a moment at every restart, driver off.
PIN_SUPPLY_ON = 43   # D6
PIN_COUNT = None     # None: count the STEP pin itself. Or a jumper pin (8 = D9).
# Home mark: "none", "digital" (a switch type sensor) or "analog" (a linear
# Hall sensor and a magnet). Analog needs an ADC1 pin (GPIO 1 to 10 on the S3
# and S2): ADC2 cannot be read while Wi-Fi is on. Keep off strapping pins.
HOME_MODE = "none"
PIN_HOME = 7         # D8
HOME_ACTIVE = 0      # digital only: level when the sensor sees the mark
HOME_PULL_UP = True  # digital only

UART_ID = 1
UART_BAUD = 115200
TMC_ADDRESS = 0      # MS1 and MS2 both low (module default)

COUNTER = "auto"     # "auto": use the pulse counter. "none": position from time x rate.
PCNT_UNIT = 0

TCP_PORT = 7070
MAX_CLIENTS = 3

LOG_ROWS = 2000
SCAN_ROWS = 1000     # rows kept by the scan command

# Watchdog in milliseconds. 0 is off. With it on, stopping the program on the
# REPL restarts the board after this time: send "hold" over USB first.
WDT_MS = 8000
TICK_MS = 10
MIN_SPS = 16         # lowest pulse rate the PWM is asked for
HARD_MAX_SPS = 40000
