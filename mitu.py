#!/usr/bin/env python3
"""Xiaomi Mitu Builder ("Mibot") over BLE (BlueZ D-Bus, Nordic UART).

usage: mitu.py CMD [CMD ...]      (commands run in order, all notifications are printed)
  hs            app handshake 57 01 02 AA
  connect       55 01 01 ...
  null          55 01 02 ...
  pid           read balance PID   55 03 00 01
  reg           register 55 05 01  (!! started the motors on its own 2026-12-12 – avoid)
  vol N         volume 0..15       55 02 03 00 N
  stop          rocker centre      55 02 02 00 80 80 80 (app moveAllStop) + 80 00 80
  drive X Y S   rocker X,Y 0..255 (centre 128) for S seconds, resent every 0.1 s, then stop
  raw B1 B2 B3 [D4 ...]           any frame (hex), checksum/AA added
  machine N     choose machine/mode 55 02 05 01 N (app: 1 = cube mode on entering, 0 = back)
  cube ID SP ANG  motor rotate 55 02 02 04 ID SP ANG: SP signed -100..100 (+ = clockwise, - = ccw), ANG degrees uint16 BE;
                acked by 55 02 02 05 ID (needs machine 1 first; verified 2026-12-12)
  wait S        listen S seconds

Frame: 20 bytes 55 | B1 B2 B3 | data B4..B17 | XOR(B0..B17) | AA (see ~/nas/share/mitu/PROTOKOLL.md)
"""
import os
import sys
import time

import dbus
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import i18n  # noqa: E402

# Your brick's BLE address. Find it with: bluetoothctl -> scan le -> look for "Mibot".
# Override without editing the file:  MITU_MAC=AA:BB:CC:DD:EE:FF python3 mitu.py ...
MAC = os.environ.get("MITU_MAC", "AA:BB:CC:DD:EE:FF")   # placeholder: set MITU_MAC to your brick
WR = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
RD = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"
PROPS = "org.freedesktop.DBus.Properties"

DBusGMainLoop(set_as_default=True)
bus = dbus.SystemBus()


def objects():
    om = dbus.Interface(bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager")
    return om.GetManagedObjects()


def frame(b1, b2, b3=0, data=()):
    f = [0] * 20
    f[0], f[1], f[2], f[3] = 0x55, b1, b2, b3
    for i, v in enumerate(data):
        f[4 + i] = v & 0xFF
    x = 0
    for v in f[:18]:
        x ^= v
    f[18], f[19] = x, 0xAA
    return bytes(f)


class Mitu:
    def __init__(self):
        self.inbox = []
        path = "/org/bluez/hci0/dev_" + MAC.replace(":", "_")
        if path not in objects():
            ad = dbus.Interface(bus.get_object("org.bluez", "/org/bluez/hci0"), "org.bluez.Adapter1")
            ad.StartDiscovery()
            self.pump(6)
            ad.StopDiscovery()
        self.path = path
        self.dev = dbus.Interface(bus.get_object("org.bluez", path), "org.bluez.Device1")
        if not self.prop("Connected"):
            self.dev.Connect()
        t0 = time.time()
        while not self.prop("ServicesResolved"):
            if time.time() - t0 > 10:
                sys.exit(i18n.t("cli.services_timeout"))
            self.pump(0.2)
        rd = wr = None
        for p, ifs in objects().items():
            c = ifs.get("org.bluez.GattCharacteristic1")
            if c and p.startswith(path):
                u = str(c["UUID"]).lower()
                if u == RD:
                    rd = p
                elif u == WR:
                    wr = p
                    self.flags = [str(x) for x in c.get("Flags", [])]
        self.wr = dbus.Interface(bus.get_object("org.bluez", wr), "org.bluez.GattCharacteristic1")
        self.rd = dbus.Interface(bus.get_object("org.bluez", rd), "org.bluez.GattCharacteristic1")
        self.rd_path = rd
        bus.add_signal_receiver(self._changed, "PropertiesChanged", PROPS, path=rd)
        self.rd.StartNotify()
        print(i18n.t("cli.connected_flags"), self.flags)

    def prop(self, name):
        return bus.get_object("org.bluez", self.path).Get("org.bluez.Device1", name, dbus_interface=PROPS)

    def _changed(self, iface, changed, invalidated):
        if "Value" in changed:
            v = bytes(changed["Value"])
            if v[1:3] != b"\x01\x02":          # hide the 55 01 02 keepalive
                print("RX", v.hex(" "))

    def pump(self, seconds):
        ctx = GLib.MainContext.default()
        end = time.time() + seconds
        while time.time() < end:
            ctx.iteration(False)
            time.sleep(0.01)

    def send(self, data, wait=1.0):
        print("TX", data.hex(" "))
        self.wr.WriteValue(dbus.Array(data, signature="y"), {"type": "request"})
        self.pump(wait)

    def close(self):
        try:
            self.rd.StopNotify()
        except dbus.DBusException:
            pass
        self.dev.Disconnect()


def _extract_lang(args):
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--lang", "-l") and i + 1 < len(args):
            i18n.set_lang(args[i + 1])
            i += 2
        elif a.startswith("--lang="):
            i18n.set_lang(a.split("=", 1)[1])
            i += 1
        else:
            rest.append(a)
            i += 1
    return rest


def main(args):
    args = _extract_lang(args)
    if not args:
        print(i18n.t("cli.usage"))
        return
    m = Mitu()
    try:
        m.pump(0.5)
        i = 0
        while i < len(args):
            a = args[i]
            i += 1
            if a == "hs":
                m.send(bytes([0x57, 0x01, 0x02, 0xAA]))
            elif a == "connect":
                m.send(frame(1, 1))
            elif a == "null":
                m.send(frame(1, 2))
            elif a == "pid":
                m.send(frame(3, 0, 1))
            elif a == "reg":
                m.send(frame(5, 1))
            elif a == "vol":
                m.send(frame(2, 3, 0, [int(args[i])]))
                i += 1
            elif a == "stop":
                m.send(frame(2, 2, 0, [0x80, 0x80, 0x80]), 0.1)
                m.send(frame(2, 2, 0, [0x80, 0x00, 0x80]), 0.3)
            elif a == "drive":
                x, y, secs = int(args[i]), int(args[i + 1]), min(float(args[i + 2]), 10.0)
                i += 3
                end = time.time() + secs
                try:
                    while time.time() < end:
                        m.send(frame(2, 2, 0, [x & 0xFF, 0, y & 0xFF]), 0.1)
                finally:
                    for _ in range(3):
                        m.send(frame(2, 2, 0, [0x80, 0x80, 0x80]), 0.1)
            elif a == "raw":
                vals = []
                while i < len(args) and all(c in "0123456789abcdefABCDEFx" for c in args[i]):
                    vals.append(int(args[i], 16))
                    i += 1
                m.send(frame(vals[0], vals[1], vals[2] if len(vals) > 2 else 0, vals[3:]))
            elif a == "machine":
                m.send(frame(2, 5, 1, [int(args[i])]))
                i += 1
            elif a == "cube":
                mid, sp, ang = int(args[i]), int(args[i + 1]), int(args[i + 2])
                i += 3
                m.send(frame(2, 2, 4, [mid, sp, (ang >> 8) & 0xFF, ang & 0xFF]))
            elif a == "wait":
                m.pump(float(args[i]))
                i += 1
            else:
                print(i18n.t("cli.unknown_cmd"), a)
        m.pump(1.0)
    finally:
        try:
            m.send(frame(2, 2, 0, [0x80, 0x80, 0x80]), 0.1)   # always leave it stopped
        except Exception:
            pass
        m.close()


if __name__ == "__main__":
    main(sys.argv[1:])
