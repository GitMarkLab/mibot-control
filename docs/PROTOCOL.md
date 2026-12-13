# Mibot BLE protocol

Transport: **Nordic UART Service**. Write frames to `6e400002-…`, receive notifications on
`6e400003-…`. After connecting, the app sends the handshake `57 01 02 AA` (write succeeds, no reply).

## Frame format (20 bytes)

```
55 | B1 B2 B3 | B4 … B17 (payload) | B18 = XOR(B0..B17) | AA
```

`55` start, `AA` end, one XOR checksum byte over bytes 0..17.

## Commands (app → brick)

| Meaning | B1 B2 B3 | Payload |
|---|---|---|
| Connect | `01 01 00` | – |
| Null / keepalive | `01 02 00` | – |
| **Live drive (Rocker)** | `02 02 00` | `B4=X 00 B6=Y 00` — X = throttle (both motors), Y = turn; `0x80` = centre/stop |
| **Single motor rotate** | `02 02 04` | `ID SP A_hi A_lo` — SP signed = direction (+ CW, − CCW), **magnitude inverted** (small = fast); A = angle in degrees (uint16 BE) |
| Volume | `02 03 00` | `B4` = 0..15 |
| Choose machine/mode | `02 05 01` | `B4` — `1` = single-motor mode (balance off), `0` = back |
| Get balance PID | `03 00 01` | – |
| **Program upload** | `02 07 00` | see below |

**Motors must be "armed" first** (send `02 05 01 01`, wait ~1 s) before live drive or single-motor
commands take effect. Send both wheel frames back-to-back (write-without-response) for them to start
together. The acceleration/brake ramp is done in firmware and cannot be disabled via these commands.

### Acknowledgements / telemetry (brick → app)

| Meaning | Bytes |
|---|---|
| Single-motor done | `55 02 02 05 ID` |
| Battery (comes on connect) | `55 02 06 00 C8 00 00 00 HI LO` = millivolts (e.g. `2D 46` ≈ 11.59 V) |
| Live sensor (likely gyro/tilt/position) | `55 02 06 00 CA … WW …` (value changes while moving) |
| Periodic port/motor status | `55 02 06 00 03/04/07/08/0A …` |
| Notice / ack | `55 01 05 01 XX` (`06` = charger plugged in, motors locked) |

## Program format (`02 07`) — runs autonomously on the brick

When you press play, the app uploads the **whole** program; the brick then executes it on its own and
the phone only polls telemetry. A program is a sequence of `55 02 07 00 <op> …` step frames, each with
an incrementing **step id** in byte 17, wrapped in enter/begin/end frames:

```
55 01 05 00 0C                     enter programming
55 01 03 00 01 02 07 01 .. .. N    block begin   (N = number of 02 07 frames)
55 02 07 00 A1 <mode> … <step>     PROGRAM START   (mode byte: Free control = 01)
55 02 07 00 A4 01 00 <t10> … <step> WAIT           (t10 = seconds × 10, i.e. 0.1 s units)
55 02 07 00 2C <mid> <sp> 00 <t10> FF 01 <m> … <step>  MOTOR MOVE
55 02 07 00 2A 00 01 0F <sound> … <step>  MUSIC
55 02 07 00 A2 00 … <laststep>     PROGRAM END
55 01 03 01 01 02 07 01 .. .. N    block end
55 01 03 00 01 02 08 01 …          run
55 01 03 01 01 02 08 01 …
```

### MOTOR MOVE (`2C`) fields

- `mid` (byte 5): motor id — `01` = Motor A (verified). `02` = Motor B (inferred, untested).
- `sp` (byte 6): direction + speed. `0x80` = centre. Forward = `128 + mag`, reverse = `128 − mag`,
  where `mag ≈ displayed_speed × 1.25`, saturating around 20 (speed 1 → 129, speed 16 → 148,
  reverse 15 → 108). Fine curve for mid values not yet calibrated.
- byte 10 = `01`; byte 11 `m` = **mode**: `01` = time mode, `00` = rounds mode.
- **time mode:** byte 8 = `seconds × 10`, byte 9 = `0xFF`.
- **rounds mode:** bytes 6–7 (little-endian) = distance in encoder counts (≈ 312 per revolution);
  speed is in byte 8. Rounds-mode speed not yet calibrated.

### WAIT (`A4`)

byte 7 = `seconds × 10` (so `00 14` = 2.0 s). The app also auto-appends a WAIT after each music step,
roughly equal to the sound's length.

### MUSIC (`2A`)

`2A 00 01 0F <sound_id>` — byte 8 is a **global sound id** (the category in the app UI is just a
grouping). Measured: Doorbell = `0x1D`, Roar = `0x19`. Capture more to build a full table.

## Do NOT send

- `55 05 01` (register) — observed to start the motors on its own.
- `55 06 …` (calibration) — overwrites the factory balance calibration.
