# Turntable firmware

MicroPython firmware for a small lab turntable: a Seeed XIAO ESP32S3, a
TMC2209 stepper driver (BigTreeTech V1.3 module) and a small geared stepper
motor. A PC turns the plate over Wi-Fi or USB with one line of JSON per
command, and reads back a log of the motion with precise times.

This repository holds exactly the files that live on the board. The board
fetches them itself with [ugit](https://github.com/turfptax/ugit).

## Wiring

| XIAO pin | GPIO | Goes to |
|---|---|---|
| D1 | 2 | driver EN |
| D2 | 3 | 1 kOhm resistor, then driver PDN_UART |
| D3 | 4 | driver PDN_UART, direct |
| D4 | 5 | driver STEP |
| D5 | 6 | driver DIR |
| 3V3 | | driver VIO |
| GND | | driver GND |

Pins and other fixed values are in `ttcfg.py`.

## First load, over USB

1. Flash MicroPython for the ESP32-S3 (tested with 1.30.0).
2. Copy `ugit.py` from the ugit repository and every `.py` file from here.
3. Store the network over USB: `wifi action=set ssid=... password=...`.
   The password lives in `wifi.json` on the board and nowhere else.
4. Write `config.json` on the board so that ugit knows where to look:
   `{"user": "turfptax", "repository": "turntable-firmware", "branch": "main"}`

## Updates over Wi-Fi

Send `{"cmd": "update", "action": "start"}`. The board then:

1. restarts, and before the program is loaded asks GitHub what changed
2. makes a backup of its files (ugit's backup) and fetches the changed ones
3. restarts and runs the new version on trial

The new version is kept as soon as a PC gets an answer from it over Wi-Fi.
If it does not start, or nobody reaches it within ten minutes, the backup is
put back and the old version runs again. `{"cmd": "update"}` tells what
happened last.

If the program ever stops by itself, the board looks for a newer version at
the next start, a little later each time, with the motor driver off.

`main.py` is the part that puts a failed update back. ugit is told to leave
it alone, so it is changed over USB only. The same goes for `wifi.json`,
`settings.json` and `config.json`.

For work on the REPL over USB, send `{"cmd": "hold"}` over USB: the next
start does not run the program (and so does not start the watchdog).

## Files

| File | What it does |
|---|---|
| `main.py` | start up, driver off first, update or put back when asked |
| `ota.py` | the update steps around ugit |
| `app.py` | the main loop |
| `proto.py` | the commands |
| `stepper.py` | ramps, moves, homing |
| `tmc2209.py` | the driver's serial line |
| `hw.py` | pins, pulse counter, Hall sensor input |
| `hall.py` | finding the home mark with a Hall sensor |
| `net.py` | Wi-Fi with reconnect, and the TCP server |
| `settings.py` | stored values (currents, speeds, steps per turn) |
| `timebase.py` | clock and ring log |
| `ttcfg.py` | pins and fixed values |
