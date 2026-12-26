#!/usr/bin/env python3
"""Web control page for the Xiaomi Mitu brick ("Mibot") on the Jetson: http://<jetson>:8107/

usage: python3 mitu_web.py [PORT]

Single thread: the HTTP server is polled with a short timeout and the GLib/D-Bus loop
is pumped in between, so BLE notifications keep arriving. Uses mitu.py (same folder).

Decoded protocol (see ~/nas/share/mitu/capture/README.md), all frames 55 .. XOR AA:
  Live-Fahren (differential): 55 02 02 00 X 00 Y 00   X=Schub (beide), Y=Drehen, 0x80=Mitte
  Einzelmotor (cube):         55 02 02 04 ID SP A_hi A_lo
  Lautstärke:                 55 02 03 00 N            (0..15)
  Programm (02 07, autonom):  a1=Start, a4=Wait(0.1s), 2c MID=Motor, 2a=Musik, a2=Ende
  Telemetrie (RX):            55 02 06 00 c8 (Akku), ca (Gyro/Neigung)
"""
import json
import os
import socketserver
import sys
import time
import traceback
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import i18n  # noqa: E402
import mitu  # noqa: E402


def _parse_args(argv):
    port = 8107
    lang = None
    it = iter(argv)
    for a in it:
        if a in ("--lang", "-l"):
            lang = next(it, None)
        elif a.startswith("--lang="):
            lang = a.split("=", 1)[1]
        elif a.isdigit():
            port = int(a)
    return port, lang


PORT, _CLI_LANG = _parse_args(sys.argv[1:])
if _CLI_LANG:
    i18n.set_lang(_CLI_LANG)

SOUNDS = [("sound.doorbell", 0x1d), ("sound.roar_dino", 0x19), ("sound.sound_0x15", 0x15),
          ("sound.sound_0x21", 0x21), ("sound.sound_0x10", 0x10)]

state = {"m": None, "log": [], "mode": None, "acks": {}, "batt": None,
         "gyro": None, "scan": [], "drive": None, "active": False}


def _append_log(entry, text):
    state["log"].append(entry)
    del state["log"][:-80]
    print(text, flush=True)


def log(s):
    _append_log({"ts": time.strftime("%H:%M:%S "), "raw": s}, s)


def log_t(key, **kwargs):
    _append_log({"ts": time.strftime("%H:%M:%S "), "key": key, "kw": kwargs},
                i18n.t(key, **kwargs))


def on_rx(iface, changed, inv):
    if "Value" not in changed:
        return
    v = bytes(changed["Value"])
    if v[1:3] == b"\x01\x02":
        return
    if v[1:5] == b"\x02\x06\x00\xc8":
        state["batt"] = (v[8] << 8 | v[9]) / 1000.0
        return
    if v[1:5] == b"\x02\x06\x00\xca":
        state["gyro"] = v[6:14].hex(" ")
        return
    if v[1:4] == b"\x02\x02\x05":
        state["acks"][v[4]] = time.strftime("%H:%M:%S")
        log_t("log.ack_motor", id=v[4])
    elif v[1:5] == b"\x01\x05\x01\x06":
        log_t("log.charger_locked")
    elif v[1:3] != b"\x02\x06":
        log("RX " + v.hex(" "))


def scan():
    try:
        ad = mitu.dbus.Interface(mitu.bus.get_object("org.bluez", "/org/bluez/hci0"),
                                 "org.bluez.Adapter1")
        try:
            ad.StartDiscovery()
        except mitu.dbus.DBusException:
            pass
        end = time.time() + 4
        ctx = mitu.GLib.MainContext.default()
        while time.time() < end:
            ctx.iteration(False)
            time.sleep(0.01)
        try:
            ad.StopDiscovery()
        except mitu.dbus.DBusException:
            pass
    except Exception as e:
        log_t("log.scan_error", err=e)
    found = []
    for p, ifs in mitu.objects().items():
        d = ifs.get("org.bluez.Device1")
        if not d:
            continue
        addr = str(d.get("Address", ""))
        found.append({"addr": addr, "name": str(d.get("Name", d.get("Alias", "?"))),
                      "rssi": int(d.get("RSSI", 0)) if "RSSI" in d else None,
                      "mibot": addr.upper() == mitu.MAC.upper() or str(d.get("Name", "")) == "Mibot"})
    found.sort(key=lambda x: (not x["mibot"], -(x["rssi"] or -999)))
    state["scan"] = found
    found_mibot = i18n.t("log.scan_mibot_found") if any(f["mibot"] for f in found) else ""
    log_t("log.scan_result", count=len(found), found=found_mibot)
    return found


def connect():
    if state["m"]:
        return state["m"]
    m = mitu.Mitu()
    m._changed = lambda *a: None
    mitu.bus.add_signal_receiver(on_rx, "PropertiesChanged", mitu.PROPS, path=m.rd_path)
    m.send(bytes([0x57, 1, 2, 0xAA]), 0.2)
    m.send(mitu.frame(1, 1), 0.5)
    state["m"] = m
    log_t("log.connected")
    return m


def ensure_active():
    """Motoren 'scharf' schalten (Modus 1) – nötig, bevor Fahren/Motor reagiert."""
    connect()
    if not state["active"]:
        write(mitu.frame(2, 5, 1, [1]), 0.0)
        state["mode"] = 1
        state["m"].pump(1.2)                 # Brick braucht einen Moment nach dem Modus-Wechsel
        state["active"] = True
        log_t("log.motors_activated")


def disconnect():
    m = state["m"]
    state["m"] = None
    state["active"] = False
    if m:
        try:
            for _ in range(3):                # auf jeden Fall stoppen
                m.send(mitu.frame(2, 2, 0, [0x80, 0x80, 0x80]), 0.06)
            m.send(mitu.frame(2, 2, 0, [0x80, 0x00, 0x80]), 0.08)
            m.send(mitu.frame(2, 5, 1, [0]), 0.2)
            m.close()
        except Exception:
            pass
        state["mode"] = None
        log_t("log.disconnected")


def write(data, wait=0.0, typ="command"):
    m = connect()
    try:
        m.wr.WriteValue(mitu.dbus.Array(data, signature="y"), {"type": typ})
    except mitu.dbus.DBusException as e:
        log_t("log.dbus_reconnect", err=e.get_dbus_name())
        state["m"] = None
        m = connect()
        m.wr.WriteValue(mitu.dbus.Array(data, signature="y"), {"type": typ})
    if wait:
        m.pump(wait)


def motor_frame(mid, speed, angle):
    speed = max(-100, min(100, int(speed)))
    mag = 101 - max(1, abs(speed))
    speed = mag if speed >= 0 else -mag
    angle = max(0, min(65535, int(angle)))
    return mitu.frame(2, 2, 4, [mid, speed & 0xFF, angle >> 8, angle & 0xFF])


def speed_byte(disp_speed, forward):
    mag = min(20, max(1, round(abs(disp_speed) * 1.25)))
    return (0x80 + mag) if forward else (0x80 - mag)


def build_program(steps, mode=1):
    frames = []
    sid = 1
    frames.append(mitu.frame(2, 7, 0, [0xA1, mode] + [0] * 11 + [sid]))
    last = sid
    for s in steps:
        sid += 1
        if s["t"] == "wait":
            d = max(1, min(255, round(float(s["sec"]) * 10)))
            frames.append(mitu.frame(2, 7, 0, [0xA4, 1, 0, d, 0, 0, 0, 0, 0, 0, 0, last, 0, sid]))
        elif s["t"] == "move":
            sp = speed_byte(int(s["speed"]), bool(s["fwd"]))
            d = max(1, min(255, round(float(s["sec"]) * 10)))
            mid = int(s.get("motor", 1)) or 1          # 1=Motor A (2c 01), 2=Motor B (2c 02, exp.)
            frames.append(mitu.frame(2, 7, 0, [0x2C, mid, sp, 0, d, 0xFF, 1, 1, 0, 0, 0, 0, 0, sid]))
        elif s["t"] == "music":
            frames.append(mitu.frame(2, 7, 0, [0x2A, 0, 1, 0x0F, int(s["id"]) & 0xFF,
                                               0, 0, 0, 0, 0, 0, 0, 0, sid]))
        last = sid
    frames.append(mitu.frame(2, 7, 0, [0xA2, 0] + [0] * 11 + [last]))
    return frames


def upload_program(steps):
    frames = build_program(steps)
    n = len(frames)
    connect()
    write(mitu.frame(1, 5, 0, [0x0C]), 0.3)
    write(mitu.frame(1, 3, 0, [1, 2, 7, 1, 0, 0, 0, n]), 0.15)
    for f in frames:
        write(f, 0.12)
    write(mitu.frame(1, 3, 1, [1, 2, 7, 1, 0, 0, 0, n]), 0.15)
    write(mitu.frame(1, 3, 0, [1, 2, 8, 1, 0, 0, 0, 0]), 0.15)
    write(mitu.frame(1, 3, 1, [1, 2, 8, 1, 0, 0, 0, 0]), 0.15)
    log_t("log.program_uploaded", count=len(steps))


def api(cmd, q, body=None):
    if cmd == "lang":
        i18n.set_lang(q.get("lang"))
    elif cmd == "scan":
        scan()
    elif cmd == "connect":
        connect()
        ensure_active()                      # Motoren gleich scharf -> Joystick geht sofort
    elif cmd == "disconnect":
        disconnect()
    elif cmd == "activate":
        n = int(q.get("n", 1))
        if n:
            state["active"] = False
            ensure_active()
        else:
            write(mitu.frame(2, 2, 0, [0x80, 0x80, 0x80]))
            write(mitu.frame(2, 5, 1, [0]), 0.2)
            state["active"] = False
            state["mode"] = 0
            log_t("log.motors_off")
    elif cmd == "mode":
        n = int(q.get("n", 1))
        write(mitu.frame(2, 5, 1, [n]), 0.2)
        state["mode"] = n
        state["active"] = (n == 1)
        log_t("log.mode_set", n=n)
    elif cmd == "drive":
        ensure_active()
        x, y = int(q.get("x", 128)), int(q.get("y", 128))
        write(mitu.frame(2, 2, 0, [x & 0xFF, 0, y & 0xFF]))
        state["drive"] = (x, y)
    elif cmd == "stop":
        write(mitu.frame(2, 2, 0, [0x80, 0x80, 0x80]))
        write(mitu.frame(2, 2, 0, [0x80, 0x00, 0x80]))
        state["drive"] = None
    elif cmd == "vol":
        n = max(0, min(15, int(q.get("n", 8))))
        write(mitu.frame(2, 3, 0, [n]), 0.1)
        log_t("log.volume_set", n=n)
    elif cmd == "motor":
        ids = [int(x) for x in q.get("ids", "1").split(",") if x]
        sp, ang = int(q.get("speed", 50)), int(q.get("angle", 360))
        ensure_active()
        frames = [motor_frame(mid, sp, ang) for mid in ids]
        connect()
        for f in frames:
            state["m"].wr.WriteValue(mitu.dbus.Array(f, signature="y"), {"type": "command"})
        log_t("log.motor_cmd", ids="+".join(map(str, ids)), speed=sp, angle=ang)
    elif cmd == "music":
        sid = int(q.get("id", "29"))
        upload_program([{"t": "music", "id": sid}, {"t": "wait", "sec": 3}])
        log_t("log.music_cmd", id=sid)
    elif cmd == "program":
        steps = (body or {}).get("steps", [])
        if not steps:
            log_t("log.program_empty")
        else:
            upload_program(steps)
    return status(q.get("lang"))


def _render_log(entry, lang):
    if "raw" in entry:
        return entry["ts"] + entry["raw"]
    return entry["ts"] + i18n.t(entry["key"], lang=lang, **entry["kw"])


def status(lang=None):
    active_lang = i18n.normalize_lang(lang) or i18n.get_lang()
    sounds = {i18n.t(k, lang=active_lang): sid for k, sid in SOUNDS}
    logs = [_render_log(e, active_lang) for e in state["log"][-28:]]
    return {"connected": bool(state["m"]), "mode": state["mode"], "active": state["active"],
            "log": logs, "acks": state["acks"], "batt": state["batt"],
            "gyro": state["gyro"], "scan": state["scan"], "sounds": sounds, "lang": active_lang}


PAGE = r"""<!doctype html><html lang=__DEFAULT_LANG__><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title data-i18n="title">Mitu-Steuerung</title><style>
*{box-sizing:border-box}
body{font-family:system-ui,sans-serif;background:#141414;color:#eee;margin:0;padding:12px;max-width:720px}
.hdr{display:flex;align-items:center;justify-content:space-between;gap:8px;margin:.2em 0 .5em}
h1{font-size:1.25em;color:#ff5a3c;margin:0}
h2{font-size:.95em;color:#ff9478;margin:.3em 0 .5em;text-transform:uppercase;letter-spacing:.04em}
.card{background:#222;border-radius:14px;padding:13px;margin-bottom:12px}
button{background:#ff5a3c;color:#fff;border:0;border-radius:10px;padding:10px 13px;font-size:1em;margin:3px;cursor:pointer}
button.g{background:#444}button.b{background:#2e7d5b}button.s{background:#333;padding:7px 10px;font-size:.88em}
button.t{background:#2b2b2b;color:#ccc;border-radius:10px 10px 0 0;margin:0 2px 0 0}
button.t.on{background:#ff5a3c;color:#fff}
input[type=range]{width:100%}input[type=number]{width:62px;background:#333;color:#eee;border:0;border-radius:6px;padding:6px}
label{display:block;margin-top:8px;color:#bbb}
select{background:#333;color:#eee;border:0;border-radius:8px;padding:8px;font-size:.95em}
.v{float:right;color:#fff;font-weight:bold}
pre{background:#111;padding:8px;border-radius:8px;font-size:.76em;max-height:170px;overflow:auto;white-space:pre-wrap}
#st{font-weight:bold}.row{display:flex;flex-wrap:wrap;align-items:center;gap:4px}
.muted{color:#999;font-size:.83em;margin-top:6px}
table{width:100%;border-collapse:collapse;font-size:.84em}td{padding:3px 4px;border-bottom:1px solid #333}
.mibot{color:#6ee7a0;font-weight:bold}
#joy{width:200px;height:200px;border-radius:50%;background:radial-gradient(circle,#2d2d2d,#1c1c1c);margin:8px auto;position:relative;touch-action:none;border:2px solid #333}
#knob{width:70px;height:70px;border-radius:50%;background:#ff5a3c;position:absolute;left:65px;top:65px;box-shadow:0 2px 8px #000}
.tabs{display:flex;margin-bottom:0}
.pane{display:none}.pane.on{display:block}
.blk{background:#2e2e38;border-left:5px solid #ff5a3c;border-radius:8px;padding:8px;margin:5px 0;cursor:grab}
.blk.mv{border-color:#ff5a3c}.blk.wt{border-color:#4a90d9}.blk.mu{border-color:#45b36b}
.blk .x{float:right;background:#633;border-radius:6px;padding:2px 8px;cursor:pointer}
#canvas{position:relative;height:300px;background:#1b1b1b;border-radius:10px;overflow:hidden;border:1px dashed #444}
.node{position:absolute;background:#2e2e38;border:2px solid #ff5a3c;border-radius:8px;padding:6px 8px;min-width:120px;cursor:move;font-size:.85em;touch-action:none}
.node.start{border-color:#45b36b}.node.end{border-color:#d94a4a}
.node .x{float:right;color:#f88;cursor:pointer;margin-left:6px}
svg.wires{position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none}
</style></head><body>
<div class=hdr>
<h1>🤖 <span data-i18n="title">Mitu-Steuerung</span></h1>
<select id=langsel aria-label="Language" onchange="setLang(this.value)">
<option value="de">DE</option><option value="en">EN</option><option value="fr">FR</option>
</select>
</div>

<div class=card><span id=st>…</span>
<div class=row style="margin-top:8px">
<button class=b onclick="c('connect')" data-i18n="connect">Verbinden</button>
<button class=g onclick="c('disconnect')" data-i18n="disconnect">Trennen</button>
<button class=g onclick="c('scan')" data-i18n="scan">🔍 Scan</button>
<button class=g id=mbtn onclick="toggleMotors()" data-i18n="motors_on">⚙ Motoren an</button></div>
<div id=scan class=muted></div>
<div class=muted data-i18n="ble_hint">Nur EIN Gerät gleichzeitig per Bluetooth – in der Handy-App vorher „Trennen“.</div></div>

<div class=tabs>
<button class="t on" id=tab_fahren onclick="tab('fahren')" data-i18n="tab_drive">🕹 Fahren</button>
<button class="t" id=tab_blocks onclick="tab('blocks')" data-i18n="tab_blocks">🧩 Blöcke</button>
<button class="t" id=tab_flow onclick="tab('flow')" data-i18n="tab_flow">🔗 Dataflow</button>
</div>

<!-- FAHREN -->
<div class="pane on" id=pane_fahren>
<div class=card><h2 data-i18n="diff_drive">Differential-Fahren</h2>
<div id=joy><div id=knob></div></div>
<label><span data-i18n="speed">Tempo</span> <span class=v id=dv>70</span></label>
<input type=range id=dsp min=5 max=120 step=1 value=70 oninput="dv.textContent=this.value">
<div class=row style="justify-content:center">
<button class=g onmousedown="hold(0,1)" onmouseup="rel()" ontouchstart="hold(0,1)" ontouchend="rel()" data-i18n="btn_fwd">▲ vor</button>
<button class=g onmousedown="hold(0,-1)" onmouseup="rel()" ontouchstart="hold(0,-1)" ontouchend="rel()" data-i18n="btn_back">▼ zurück</button>
<button class=g onmousedown="hold(-1,0)" onmouseup="rel()" ontouchstart="hold(-1,0)" ontouchend="rel()" data-i18n="btn_left">↺ links</button>
<button class=g onmousedown="hold(1,0)" onmouseup="rel()" ontouchstart="hold(1,0)" ontouchend="rel()" data-i18n="btn_right">↻ rechts</button>
<button onclick="rel()" data-i18n="btn_stop">■ Stop</button></div>
<div class=muted data-i18n="drive_hint">Joystick ziehen oder Tasten halten. Vor = beide Motoren, Drehen = einer vor/einer zurück.</div></div>

<div class=card><h2 data-i18n="single_motor">Einzelmotor (Winkel)</h2>
<label><span data-i18n="speed">Tempo</span> <span class=v id=spv>50 %</span></label>
<input type=range id=sp min=5 max=100 step=5 value=50 oninput="spv.textContent=this.value+' %'">
<label><span data-i18n="angle">Winkel</span> <span class=v id=anv>360°</span></label>
<input type=range id=an min=10 max=3600 step=10 value=360 oninput="anv.textContent=this.value+'°'">
<div class=row style="margin-top:8px">
<button onclick="go('1',1)">M1 ↻</button><button onclick="go('1',-1)">M1 ↺</button>
<button onclick="go('2',1)">M2 ↻</button><button onclick="go('2',-1)">M2 ↺</button>
<button onclick="go('1,2',1)"><span data-i18n="both">Beide</span> ↻</button><button onclick="go('1,2',-1)"><span data-i18n="both">Beide</span> ↺</button></div></div>

<div class=card><h2 data-i18n="sound_vol">Sound & Lautstärke</h2>
<div class=row><select id=snd></select><button onclick="c('music',{id:snd.value})" data-i18n="play">▶ Abspielen</button></div>
<label><span data-i18n="volume">Lautstärke</span> <span class=v id=vv>8</span></label>
<input type=range id=vol min=0 max=15 step=1 value=8 oninput="vv.textContent=this.value" onchange="c('vol',{n:this.value})"></div>
</div>

<!-- BLOCKS (Blockly-Stil) -->
<div class=pane id=pane_blocks>
<div class=card><h2 data-i18n="blocks_title">Blöcke (wie Blockly)</h2>
<div class=row>
<button class=s onclick="addB('move',1,1)" data-i18n="add_ma_fwd">+ Motor A vor</button>
<button class=s onclick="addB('move',1,0)" data-i18n="add_ma_back">+ Motor A zurück</button>
<button class=s onclick="addB('move',2,1)" data-i18n="add_mb_fwd">+ Motor B vor</button>
<button class=s onclick="addB('move',2,0)" data-i18n="add_mb_back">+ Motor B zurück</button>
<button class=s onclick="addB('wait')" data-i18n="add_wait">+ Warten</button>
<button class=s onclick="addB('music')" data-i18n="add_music">+ Musik</button></div>
<div id=blist style="margin-top:8px"></div>
<button class=b onclick="runBlocks()" data-i18n="upload_start">⬆ Hochladen & Start</button>
<button class=g onclick="BL=[];renderB()" data-i18n="clear">Leeren</button>
<div class=muted data-i18n="blocks_hint">Blöcke ziehen zum Umsortieren. Läuft danach autonom auf dem Roboter.</div></div>
</div>

<!-- FLOW (LabVIEW-Stil) -->
<div class=pane id=pane_flow>
<div class=card><h2 data-i18n="flow_title">Dataflow (wie LabVIEW)</h2>
<div class=row>
<button class=s onclick="addN('move',1,1)" data-i18n="add_ma_fwd">+ Motor A vor</button>
<button class=s onclick="addN('move',1,0)" data-i18n="add_ma_back">+ Motor A zurück</button>
<button class=s onclick="addN('move',2,1)" data-i18n="add_mb">+ Motor B</button>
<button class=s onclick="addN('wait')" data-i18n="add_wait">+ Warten</button>
<button class=s onclick="addN('music')" data-i18n="add_music">+ Musik</button></div>
<div id=canvas><svg class=wires id=wires></svg></div>
<button class=b onclick="runFlow()" data-i18n="upload_start">⬆ Hochladen & Start</button>
<button class=g onclick="NODES=NODES.filter(n=>n.type=='start'||n.type=='end');renderN()" data-i18n="clear">Leeren</button>
<div class=muted data-i18n="flow_hint">Knoten ziehen. Reihenfolge = von links nach rechts (Datenfluss). Start → … → Ende.</div></div>
</div>

<div class=card><h2 data-i18n="tele_log">Telemetrie & Log</h2>
<div id=tele class=muted></div><pre id=lg></pre></div>

<script>
var I18N=__I18N_JSON__;
var SERVER_LANG='__DEFAULT_LANG__';
var LANG=(function(){
 var saved=localStorage.getItem('mitu_lang');
 if(saved&&I18N[saved])return saved;
 var nav=(navigator.language||'').slice(0,2).toLowerCase();
 return I18N[nav]?nav:SERVER_LANG;
})();
function tr(key,vars){
 var d=(I18N[LANG]&&I18N[LANG].web)||{},fb=(I18N.en&&I18N.en.web)||{};
 var s=d[key]!=null?d[key]:(fb[key]!=null?fb[key]:key);
 if(vars)for(var k in vars)s=s.replace(new RegExp('\\{'+k+'\\}','g'),vars[k]);
 return s;
}
function applyStaticI18n(){
 document.documentElement.lang=LANG;
 document.title=tr('title');
 document.querySelectorAll('[data-i18n]').forEach(function(el){
  el.textContent=tr(el.dataset.i18n);
 });
 langsel.value=LANG;
}
var SOUNDS={},LAST_STATUS=null;
function setLang(l){
 if(!I18N[l])return;
 LANG=l;localStorage.setItem('mitu_lang',l);
 applyStaticI18n();
 renderB();renderN();
 c('lang',{lang:l});
}
function show(r){
 LAST_STATUS=r;
 st.textContent=(r.connected?tr('st_connected'):tr('st_disconnected'))
   +(r.active?' · '+tr('st_motors_on'):'')+(r.batt?' · '+tr('batt')+' '+r.batt.toFixed(2)+' V':'');
 mbtn.textContent=r.active?tr('motors_off'):tr('motors_on');LAST_ACTIVE=!!r.active;
 tele.innerHTML=tr('batt')+': '+(r.batt?r.batt.toFixed(2)+' V':'—')+' &nbsp; '+tr('gyro')+': '+(r.gyro||'—');
 lg.textContent=r.log.slice().reverse().join('\n');
 if(r.scan&&r.scan.length){scan.innerHTML='<table>'+r.scan.slice(0,8).map(d=>
   '<tr><td class="'+(d.mibot?'mibot':'')+'">'+(d.mibot?'★ ':'')+(d.name||'?')+'</td><td>'+d.addr+'</td><td>'+(d.rssi!=null?d.rssi+' dBm':'')+'</td></tr>').join('')+'</table>';}
 if(r.sounds){
  var prev=snd.value;snd.innerHTML='';SOUNDS=r.sounds;
  for(var k in r.sounds){opt(snd,r.sounds[k],k);}
  if(prev)snd.value=prev;
 }
}
function opt(sel,val,txt){var o=document.createElement('option');o.value=val;o.textContent=txt;sel.appendChild(o);}
function c(cmd,p){
 var q=Object.assign({lang:LANG},p||{});
 return fetch('/api/'+cmd+'?'+new URLSearchParams(q)).then(r=>r.json()).then(show).catch(e=>st.textContent=tr('error_prefix')+e);
}
function go(ids,dir){c('motor',{ids:ids,speed:sp.value*dir,angle:an.value})}
var LAST_ACTIVE=false;
function toggleMotors(){c('activate',{n:LAST_ACTIVE?0:1});}
function tab(t){['fahren','blocks','flow'].forEach(function(n){
 document.getElementById('pane_'+n).classList.toggle('on',n==t);
 document.getElementById('tab_'+n).classList.toggle('on',n==t);});if(t=='flow')renderN();}

// ---- differential live drive ----
var driveTimer=null,curAx=0,curAy=0;
function sendDrive(ax,ay){var s=+dsp.value;
 var x=Math.max(1,Math.min(255,Math.round(128+ay*s)));   // Schub (beide Motoren)
 var y=Math.max(1,Math.min(255,Math.round(128+ax*s)));   // Drehen
 c('drive',{x:x,y:y});}
function startDrive(){if(driveTimer)return;driveTimer=setInterval(function(){sendDrive(curAx,curAy);},140);sendDrive(curAx,curAy);}
function rel(){if(driveTimer){clearInterval(driveTimer);driveTimer=null;}curAx=0;curAy=0;setKnob(0,0);c('stop');}
function hold(ax,ay){curAx=ax;curAy=ay;startDrive();}
function setKnob(ax,ay){knob.style.left=(65+ax*65)+'px';knob.style.top=(65-ay*65)+'px';}
var joy=document.getElementById('joy');
function joyMove(e){var r=joy.getBoundingClientRect();var t=e.touches?e.touches[0]:e;
 var ax=(t.clientX-r.left-r.width/2)/(r.width/2);var ay=-(t.clientY-r.top-r.height/2)/(r.height/2);
 ax=Math.max(-1,Math.min(1,ax));ay=Math.max(-1,Math.min(1,ay));curAx=ax;curAy=ay;setKnob(ax,ay);startDrive();}
joy.addEventListener('pointerdown',function(e){joy.setPointerCapture(e.pointerId);joyMove(e);});
joy.addEventListener('pointermove',function(e){if(driveTimer)joyMove(e);});
joy.addEventListener('pointerup',rel);joy.addEventListener('pointercancel',rel);

// ---- Blockly-style editor ----
var BL=[];
function addB(t,motor,fwd){var b={t:t};
 if(t=='move'){b.motor=motor;b.fwd=fwd;b.speed=10;b.sec=2;}
 else if(t=='wait'){b.sec=1;}else if(t=='music'){b.id=parseInt(Object.values(SOUNDS)[0]||29);}
 BL.push(b);renderB();}
function renderB(){var h='';BL.forEach(function(b,i){
 var cls=b.t=='move'?'mv':b.t=='wait'?'wt':'mu',lbl='';
 if(b.t=='move')lbl=tr('blk_motor',{m:b.motor==2?'B':'A',dir:b.fwd?tr('dir_fwd'):tr('dir_back')})+
   '<input type=number min=1 max=16 value='+b.speed+' oninput="BL['+i+'].speed=+this.value"> , '+
   '<input type=number min=0.1 step=0.1 value='+b.sec+' oninput="BL['+i+'].sec=+this.value"> s';
 else if(b.t=='wait')lbl=tr('wait')+' <input type=number min=0.1 step=0.1 value='+b.sec+' oninput="BL['+i+'].sec=+this.value"> s';
 else lbl=tr('music')+' '+soundSel(i,b.id);
 h+='<div class="blk '+cls+'" draggable=true data-i='+i+'><span class=x onclick="BL.splice('+i+',1);renderB()">✕</span>'+lbl+'</div>';});
 blist.innerHTML=h;wireDrag();}
function soundSel(i,val){var s='<select onchange="BL['+i+'].id=+this.value">';
 for(var k in SOUNDS)s+='<option value='+SOUNDS[k]+(SOUNDS[k]==val?' selected':'')+'>'+k+'</option>';return s+'</select>';}
function wireDrag(){var items=blist.querySelectorAll('.blk');var dragI=null;
 items.forEach(function(el){
  el.ondragstart=function(){dragI=+el.dataset.i;};
  el.ondragover=function(e){e.preventDefault();};
  el.ondrop=function(e){e.preventDefault();var to=+el.dataset.i;if(dragI==null||dragI==to)return;
    var m=BL.splice(dragI,1)[0];BL.splice(to,0,m);renderB();};});}
function runBlocks(){if(!BL.length){alert(tr('no_blocks'));return;}
 fetch('/api/program?lang='+encodeURIComponent(LANG),{method:'POST',body:JSON.stringify({steps:BL})}).then(r=>r.json()).then(show);}

// ---- LabVIEW-style dataflow editor ----
var NODES=[{id:0,type:'start',x:10,y:20},{id:1,type:'end',x:560,y:20}],NID=2;
function addN(t,motor,fwd){var n={id:NID++,type:t,x:40+((NID*60)%420),y:90+((NID*40)%150)};
 if(t=='move'){n.motor=motor;n.fwd=fwd;n.speed=10;n.sec=2;}
 else if(t=='wait'){n.sec=1;}else if(t=='music'){n.id=parseInt(Object.values(SOUNDS)[0]||29);}
 NODES.push(n);renderN();}
function nodeLabel(n){
 if(n.type=='start')return tr('node_start');if(n.type=='end')return tr('node_end');
 if(n.type=='move')return tr('node_motor',{m:n.motor==2?'B':'A',dir:n.fwd?tr('dir_fwd'):tr('dir_back_short')})+
   '<br>'+tr('node_speed_short')+'<input type=number min=1 max=16 value='+n.speed+' oninput="setN('+n.id+',\'speed\',+this.value)"> '+
   '<input type=number min=0.1 step=0.1 value='+n.sec+' oninput="setN('+n.id+',\'sec\',+this.value)">s';
 if(n.type=='wait')return tr('wait')+'<br><input type=number min=0.1 step=0.1 value='+n.sec+' oninput="setN('+n.id+',\'sec\',+this.value)">s';
 if(n.type=='music'){var s=tr('music')+'<br><select onchange="setN('+n.id+',\'id\',+this.value)">';for(var k in SOUNDS)s+='<option value='+SOUNDS[k]+(SOUNDS[k]==n.id?' selected':'')+'>'+k+'</option>';return s+'</select>';}
}
function setN(id,k,v){var n=NODES.find(x=>x.id==id);if(n)n[k]=v;}
function renderN(){var cv=document.getElementById('canvas');
 cv.querySelectorAll('.node').forEach(e=>e.remove());
 NODES.forEach(function(n){var d=document.createElement('div');
  d.className='node'+(n.type=='start'?' start':n.type=='end'?' end':'');
  d.style.left=n.x+'px';d.style.top=n.y+'px';d.dataset.id=n.id;
  d.innerHTML=(n.type!='start'&&n.type!='end'?'<span class=x onclick="NODES=NODES.filter(x=>x.id!='+n.id+');renderN()">✕</span>':'')+nodeLabel(n);
  dragNode(d,n);cv.appendChild(d);});
 drawWires();}
function dragNode(d,n){d.addEventListener('pointerdown',function(e){
  if(e.target.tagName=='INPUT'||e.target.tagName=='SELECT'||e.target.tagName=='OPTION')return;
  d.setPointerCapture(e.pointerId);var sx=e.clientX-n.x,sy=e.clientY-n.y;
  function mv(ev){n.x=Math.max(0,ev.clientX-sx);n.y=Math.max(0,ev.clientY-sy);d.style.left=n.x+'px';d.style.top=n.y+'px';drawWires();}
  function up(){d.releasePointerCapture(e.pointerId);d.onpointermove=null;d.onpointerup=null;}
  d.onpointermove=mv;d.onpointerup=up;});}
function ordered(){return NODES.slice().sort((a,b)=>a.x-b.x);}
function drawWires(){var o=ordered(),s='';for(var i=0;i<o.length-1;i++){
  var a=o[i],b=o[i+1];s+='<line x1='+(a.x+60)+' y1='+(a.y+18)+' x2='+(b.x+60)+' y2='+(b.y+18)+' stroke="#ff9478" stroke-width=2 />';}
  document.getElementById('wires').innerHTML=s;}
function runFlow(){var o=ordered().filter(n=>n.type!='start'&&n.type!='end');
 if(!o.length){alert(tr('no_nodes'));return;}
 var steps=o.map(function(n){if(n.type=='move')return{t:'move',motor:n.motor,fwd:n.fwd,speed:n.speed,sec:n.sec};
   if(n.type=='wait')return{t:'wait',sec:n.sec};return{t:'music',id:n.id};});
 fetch('/api/program?lang='+encodeURIComponent(LANG),{method:'POST',body:JSON.stringify({steps:steps})}).then(r=>r.json()).then(show);}

applyStaticI18n();
c(LANG!==SERVER_LANG?'lang':'status');setInterval(()=>c('status'),1500);
</script></body></html>"""


def render_page():
    return (PAGE
            .replace("__I18N_JSON__", json.dumps(i18n.get_all_web_catalogs(), ensure_ascii=False))
            .replace("__DEFAULT_LANG__", i18n.get_lang()))


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body, code=200, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self, body=None):
        from urllib.parse import urlparse, parse_qsl
        u = urlparse(self.path)
        if u.path.startswith("/api/"):
            try:
                out = json.dumps(api(u.path[5:], dict(parse_qsl(u.query)), body)).encode()
            except Exception as e:
                traceback.print_exc()
                log_t("log.error", err=e)
                out = json.dumps(dict(status(), error=str(e))).encode()
            self._send(out)
        else:
            self._send(render_page().encode(), ctype="text/html; charset=utf-8")

    def do_GET(self):
        self._handle()

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n) if n else b""
        try:
            body = json.loads(raw or b"{}")
        except Exception:
            body = {}
        self._handle(body)


class S(socketserver.TCPServer):
    allow_reuse_address = True


def main():
    srv = S(("0.0.0.0", PORT), H)
    srv.timeout = 0.05
    ctx = mitu.GLib.MainContext.default()
    print(i18n.t("log.web_listening", port=PORT), flush=True)
    try:
        while True:
            srv.handle_request()
            while ctx.iteration(False):
                pass
    finally:
        disconnect()


if __name__ == "__main__":
    main()
