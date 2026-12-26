# Mibot Control — reverse-engineered BLE control for the Xiaomi MITU Builder robot

The Xiaomi **MITU Builder** ("Mibot") is a self-balancing building-block robot from ~2017.
Its companion app relies on a login server that **no longer works**, which bricks the toy.

This project talks to the robot **directly over Bluetooth LE** — no app, no account, no cloud.
It is the result of an evening of reverse engineering the BLE protocol, and it gives you:

- a **command-line tool** (`mitu.py`) to drive motors and send raw frames,
- a **web control page** (`mitu_web.py`) with a differential-drive joystick, single-motor control,
  sound, live telemetry, and **two visual program editors** (Blockly-style blocks and a
  LabVIEW-style dataflow canvas) that upload a program the robot then runs **autonomously**,
- a **documented protocol** ([`docs/PROTOCOL.md`](docs/PROTOCOL.md)) and the tooling used to recover it.

> This is independent, unofficial work for interoperability with hardware you own.
> "Xiaomi" and "MITU" are trademarks of their owners; this project is not affiliated with them.
> No app binaries are distributed here — you don't need them.

## Hardware

- MITU Builder kit, orange control brick, board marked **"MB6.5 2016.09.01"**
- STM32 (LQFP64) + **Nordic nRF51802** (BLE), IMU, speaker, 4× USB-C ports for motors/sensors, ~11.6 V battery
- BLE name **"Mibot"**, no pairing PIN, **Nordic UART Service** (NUS)
  - write characteristic `6e400002-b5a3-f393-e0a9-e50e24dcca9e`
  - notify characteristic `6e400003-b5a3-f393-e0a9-e50e24dcca9e`
- **Safety:** with the charger plugged in the motors are locked (the brick reports `55 01 05 01 06`).
  Out of the box the balance firmware twitches the wheel motors when the brick lies down — that's the firmware, not this software.

## Quick start

Requires Linux with **BlueZ** and the Python `dbus`/`PyGObject` bindings (used by many distros out of the box).

```bash
# 1) find your brick's address (look for "Mibot")
bluetoothctl --timeout 8 scan le

# 2) point the tools at it
export MITU_MAC=AA:BB:CC:DD:EE:FF

# 3a) command line — spin motor 1 by 360° then stop
python3 mitu.py hs connect machine 1 cube 1 50 360 wait 3 machine 0

# 3b) or the web UI
python3 mitu_web.py 8107      # then open http://<this-host>:8107/
```

Both tools support German, English, and French (`de`, `en`, `fr`) via `MITU_LANG=en`, `--lang fr`, your system `LANG`, or the language selector in the web UI header.

Only **one** BLE central can own the brick at a time — disconnect any phone app first.

## Web UI

Three tabs:

<img src="pictures/mitu-web-page.png" width="420" alt="Drive tab: joystick, single motor, sound, telemetry">


- **Drive** — differential drive: drag the joystick or hold the arrow buttons. Forward/back = both
  motors, left/right = one wheel forward, one back. Plus single-motor-by-angle and sound/volume.
- **Blocks** — Blockly-style stack of blocks (Motor A/B, Wait, Music). Reorder by dragging.
- **Dataflow** — LabVIEW-style nodes on a canvas; execution order is left → right.

Both editors generate the same on-the-wire program and upload it; the robot then runs it on its own.

| Blocks (Blockly-style) | Dataflow (LabVIEW-style) |
|---|---|
| ![Blocks editor](pictures/mibot-blocks.png) | ![Dataflow editor](pictures/mibot-dataflow.png) |

## How the protocol was recovered

Two independent angles, cross-checked:

1. **Static** — the app is a Cocos2d-x build; the game logic lives in `libcocos2dcpp.so`
   (ARM Thumb, symbols intact). `tools/disa.py` is a small capstone disassembler used to read it.
2. **Dynamic (no root needed!)** — enable the phone's Bluetooth HCI snoop log, perform one action,
   then pull the full log via `adb bugreport` and decode it:

   ```bash
   adb shell settings put secure bluetooth_hci_log 1   # once
   # ... do one thing in the app ...
   adb bugreport out                                   # unzips FS/data/log/bt/btsnoop_hci.log
   python3 tools/parse_btsnoop.py btsnoop_hci.log
   ```

   (The `dumpsys bluetooth_manager` summary only holds HCI control traffic — the full btsnoop from
   the bugreport contains the ACL/GATT payloads, i.e. the real `0x55`/`0x57` frames.)

See [`docs/PROTOCOL.md`](docs/PROTOCOL.md) for the decoded frames (drive, single motor, sound,
battery/telemetry, and the autonomous program format: start/wait/motor/music/end markers).

## What about the official app?

For completeness, this is why the official app (com.iqi.mirobotbuilder 1.5.0) stopped working and what,
in principle, would have to change to revive it. **This is a description only, not a recommendation.**

1. **Dead login.** The app only lets you in after a Xiaomi account login. It uses a login flow that
   Xiaomi has retired; the server now rejects it, so the app never gets past the login screen.
   The app remembers a successful login locally and on start-up decides from that local flag which
   screen to show. The robot functions themselves do not need the server.
2. **Bluetooth scan on newer Android.** The app targets a very old Android API and does not declare the
   location permission. Since Android 10 a BLE scan without that permission returns no devices,
   so the device list stays empty even when the robot is right next to the phone.

Making the app usable again would therefore mean modifying the app package (skipping the login decision
at start-up and adding the location permission to the manifest) and re-signing it with your own key.
In principle, an AI coding agent with shell access and the Android build tools (for example Claude Code)
can help with this: take the APK from your own phone (not from a download site), analyse it, apply the two
changes and build and sign a new package. Expect several iterations rather than a one-click result, and you
still have to uninstall the original app and install the new one yourself. Please read the next section first:

**Why this repository does not do that, and why it is not recommended:**

- The app is Xiaomi's copyrighted software. Modifying it, and especially sharing a modified APK,
  is not covered by its licence; whether a private modification for interoperability is allowed
  depends on your country. (This is not legal advice.)
- A re-signed APK from an unknown source is a security risk; you should never install one.
- It is not needed: everything the robot can do is reachable through the documented BLE protocol,
  which is what this project uses. No app binaries, patches or signing keys are included here.

## Files

| File | What |
|---|---|
| `mitu.py` | CLI + reusable `Mitu` BLE class (BlueZ D-Bus) |
| `mitu_web.py` | single-file web control server (:8107) |
| `i18n.py`, `locales/` | DE / EN / FR translations for CLI, logs, and web UI |
| `docs/PROTOCOL.md` | decoded BLE protocol |
| `tools/parse_btsnoop.py` | decode a btsnoop_hci.log into Mibot frames |
| `tools/disa.py` | small capstone disassembler for the app's `.so` |

## Status / contributions welcome

Verified: connect, differential drive, single-motor rotate, battery, sound, and the program
upload format (generated frames match real captures byte-for-byte).

Open: fine speed curve for mid values, rounds-mode speed, Motor-B program frame (`2c 02`, a guess),
a simultaneous both-motor program block, and the meaning of the `55 02 06 00 ca …` live sensor
(likely gyro/tilt). PRs and captures welcome.

## License

MIT — see [LICENSE](LICENSE).
