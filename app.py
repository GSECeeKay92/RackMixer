#!/usr/bin/env python3
"""Local control surface for the TASCAM RackMixer JACK client."""

import argparse
from graphlib import CycleError
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from native.audio import AUX_COUNT, AUX_PORT_COUNT, INITIAL_CHANNEL_COUNT, MAX_CHANNELS, MAX_OUTPUTS
from native.audio import AudioEngine, AudioError, aux_order, changed_eq, default_eq
from native.effects import MAX_EFFECTS, EffectCatalog, EffectRack, load_racks, public_plugin
from native.sample_rate import STANDARD_RATES, SampleRateControl, SampleRateError


ROOT = Path(__file__).resolve().parent
APP_NAME = "TASCAM RackMixer"
FORMATS = ("mono", "stereo")
STRIP_GROUPS = {
    "channels": ("ch", "Spur", MAX_CHANNELS, "next_channel_number"),
    "outputs": ("out", "Ausgang", MAX_OUTPUTS, "next_output_number"),
}
MAX_PORT_NUMBER = 2**31 - 1
TRACK_NAMES = ("Mikrofon", "System", "Synth", "Gitarre", "Drums", "Return")
DEMO_GAINS = (-3, -6, -2, -9, -4, -12)
MIN_DB = -60.0
MAX_DB = 6.0
MIN_STRIP_WIDTH = 64
MAX_STRIP_WIDTH = 260
APPEARANCE_KEYS = {"width", "color", "meterPre"}
JACK_RETRY_SECONDS = 2.0


class RequestError(ValueError):
    """Input that the control surface can correct."""


def new_strip(key, number, audio_format):
    prefix, label, _, _ = STRIP_GROUPS[key]
    strip = {
        "id": f"{prefix}{number}",
        "name": f"{label} {number}",
        "format": audio_format,
        "gain": 0,
        "mute": False,
        "sends": [MIN_DB] * AUX_COUNT,
    }
    if key == "channels":
        strip.update(pan=0, solo=False, eq=default_eq())
    else:
        strip["inputs"] = []
    return strip


def new_controls(demo):
    channels = [new_strip("channels", number, "stereo") for number in range(1, INITIAL_CHANNEL_COUNT + 1)]
    if demo:
        for channel, name, gain in zip(channels, TRACK_NAMES, DEMO_GAINS):
            channel.update(name=name, gain=gain)
    return {
        "channels": channels,
        "outputs": [],
        "pre_routes": {},
        "auxes": [
            {"id": f"aux{number}", "name": f"Aux {number}", "format": "stereo", "gain": 0, "mute": False}
            for number in range(1, AUX_COUNT + 1)
        ],
        "aux_routes": [],
        "master": {"gain": -2 if demo else 0, "mute": False, "sends": [MIN_DB] * AUX_COUNT},
        "effects": {},
        "appearance": {},
        "strip_order": [],
        "next_channel_number": INITIAL_CHANNEL_COUNT + 1,
        "next_output_number": 1,
    }


def mixer_order(controls):
    inputs = [strip["id"] for strip in controls["channels"]]
    buses = [strip["id"] for key in ("auxes", "outputs") for strip in controls[key]]
    return list(dict.fromkeys([*controls["strip_order"], *inputs, "master", *buses]))


def prune_pre_routes(routes, outputs):
    result = {}
    if isinstance(routes, dict):
        for output in outputs:
            output_id = output["id"]
            selected = routes.get(output_id)
            if isinstance(selected, list):
                assigned = [channel_id for channel_id in output["inputs"] if channel_id in selected]
                if assigned:
                    result[output_id] = assigned
    return result


def strip_number(strip_id, prefix):
    if not isinstance(strip_id, str) or not strip_id.startswith(prefix):
        raise ValueError("ungültige Kanal-ID")
    suffix = strip_id[len(prefix):]
    number = int(suffix)
    if not 1 <= number <= MAX_PORT_NUMBER or str(number) != suffix:
        raise ValueError("ungültige Kanal-ID")
    return number


def changed_controls(previous, patch, channel_ids=()):
    if not patch or patch.keys() - (previous.keys() - {"id", "format"}):
        raise RequestError("Unbekannte Reglereinstellung.")
    updated = previous.copy()
    for key, value in patch.items():
        if key == "name":
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 40:
                raise RequestError("Ein Spurname braucht 1 bis 40 Zeichen.")
            value = value.strip()
            try:
                value.encode("utf-8")
            except UnicodeEncodeError as error:
                raise RequestError("Der Spurname enthält ein ungültiges Zeichen.") from error
        elif key in ("mute", "solo"):
            if not isinstance(value, bool):
                raise RequestError("Ungültiger Schaltzustand.")
        elif key == "inputs":
            if not isinstance(value, list) or not all(isinstance(item, str) and item in channel_ids for item in value):
                raise RequestError("Mindestens ein zugewiesener Eingang ist unbekannt.")
            value = list(dict.fromkeys(value))
        elif key == "sends":
            if not isinstance(value, list) or len(value) != AUX_COUNT or not all(
                type(level) in (int, float) and MIN_DB <= level <= MAX_DB for level in value
            ):
                raise RequestError("Erwartet werden drei gültige Aux-Pegel.")
        elif key == "eq":
            try:
                value = changed_eq(previous["eq"], value)
            except ValueError as error:
                raise RequestError(str(error)) from error
        else:
            lower, upper = (MIN_DB, MAX_DB) if key == "gain" else (-1, 1)
            if type(value) not in (int, float) or not lower <= value <= upper:
                raise RequestError("Reglerwert außerhalb des gültigen Bereichs.")
        updated[key] = value
    return updated


def changed_appearance(previous, patch):
    updated = previous.copy()
    for key, value in patch.items():
        if value is None or (key == "meterPre" and value is False):
            updated.pop(key, None)
            continue
        if key == "meterPre":
            if value is not True:
                raise RequestError("Ungültiger Schaltzustand für die Pre-Fader-Anzeige.")
        elif key == "width":
            if type(value) is not int or not MIN_STRIP_WIDTH <= value <= MAX_STRIP_WIDTH:
                raise RequestError(f"Die Kanalbreite muss zwischen {MIN_STRIP_WIDTH} und {MAX_STRIP_WIDTH} Pixeln liegen.")
        elif not isinstance(value, str) or not re.fullmatch(r"#[\da-fA-F]{6}", value, re.ASCII):
            raise RequestError("Wähle eine Farbe im Format #RRGGBB.")
        else:
            value = value.lower()
        updated[key] = value
    return updated


def load_appearance(saved, strip_ids):
    appearance = {}
    if isinstance(saved, dict):
        for strip_id, patch in saved.items():
            if strip_id not in strip_ids or not isinstance(patch, dict):
                continue
            settings = {key: patch[key] for key in APPEARANCE_KEYS & patch.keys()}
            if not strip_id.startswith("ch"):
                settings.pop("meterPre", None)
            try:
                valid = changed_appearance({}, settings)
            except RequestError:
                continue
            if valid:
                appearance[strip_id] = valid
    return appearance


def stage_session(path, controls, demo_connections=None):
    if path is None:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    snapshot = {"version": 6, **controls}
    if demo_connections is not None:
        snapshot["connections"] = sorted(demo_connections)
    handle = tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            json.dump(snapshot, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def save_session(path, controls, demo_connections=None):
    temporary = stage_session(path, controls, demo_connections)
    if temporary:
        try:
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def load_session(path, demo):
    controls = new_controls(demo)
    connections = None
    if path is None:
        return controls, connections
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        version = saved["version"]
        if type(version) is not int or version not in (1, 2, 3, 4, 5, 6):
            raise ValueError("unbekanntes Format")
        for key in STRIP_GROUPS:
            load_session_strips(saved, controls, key, version)
        controls["pre_routes"] = prune_pre_routes(saved.get("pre_routes"), controls["outputs"])
        controls["master"] = changed_controls(controls["master"], saved["master"])
        if version >= 4:
            load_session_aux(saved, controls)
        ids = {"master"}
        ids.update(strip["id"] for group in ("channels", "outputs", "auxes") for strip in controls[group])
        if version >= 5:
            controls["effects"] = load_racks(saved.get("effects"), ids)
        controls["appearance"] = load_appearance(saved.get("appearance"), ids)
        order = saved.get("strip_order")
        if isinstance(order, list):
            controls["strip_order"] = list(dict.fromkeys(
                strip_id for strip_id in order if isinstance(strip_id, str) and strip_id in ids
            ))
        if demo and isinstance(saved.get("connections"), list):
            connections = {
                tuple(pair)
                for pair in saved["connections"]
                if isinstance(pair, list) and len(pair) == 2 and all(isinstance(item, str) for item in pair)
            }
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        print(f"{APP_NAME}: Sitzung konnte nicht geladen werden: {error}", file=sys.stderr)
        return new_controls(demo), None
    return controls, connections


def load_session_strips(saved, controls, key, version):
    prefix, _, limit, counter = STRIP_GROUPS[key]
    default_strips = controls[key] if version < 3 else []
    records = [] if version == 1 and key == "outputs" else saved[key]
    if version == 1 and key == "channels":
        limit = INITIAL_CHANNEL_COUNT
    if not isinstance(records, list) or len(records) > limit:
        raise ValueError("ungültige Kanalanzahl")
    strips = default_strips.copy()
    seen = set()
    channel_ids = {channel["id"] for channel in controls["channels"]}
    for index, record in enumerate(records):
        number = strip_number(record["id"], prefix)
        if number in seen or (version < 3 and number != index + 1):
            raise ValueError("ungültige Kanal-ID")
        seen.add(number)
        audio_format = record.get("format", "stereo")
        if audio_format not in FORMATS or (index < len(default_strips) and audio_format != "stereo"):
            raise ValueError("ungültiges Kanalformat")
        original = default_strips[index] if index < len(default_strips) else new_strip(key, number, audio_format)
        patch = {field: value for field, value in record.items() if field not in ("id", "format")}
        updated = changed_controls(original, patch, channel_ids)
        if index < len(default_strips):
            strips[index] = updated
        else:
            strips.append(updated)
    minimum = max((strip_number(strip["id"], prefix) for strip in strips), default=0) + 1
    next_number = saved[counter] if version >= 3 else minimum
    if type(next_number) is not int or not minimum <= next_number <= MAX_PORT_NUMBER + 1:
        raise ValueError("ungültige nächste Kanalnummer")
    controls[key] = strips
    controls[counter] = next_number


def load_session_aux(saved, controls):
    records = saved["auxes"]
    if not isinstance(records, list) or len(records) != AUX_COUNT:
        raise ValueError("ungültige Aux-Anzahl")
    for index, (strip, record) in enumerate(zip(controls["auxes"], records)):
        if record["id"] != strip["id"] or record["format"] != "stereo":
            raise ValueError("ungültige Aux-ID")
        patch = {key: value for key, value in record.items() if key not in ("id", "format")}
        controls["auxes"][index] = changed_controls(strip, patch)
    routes = saved["aux_routes"]
    if not isinstance(routes, list) or not all(
        isinstance(route, list) and len(route) == 2 and
        all(type(port) is int and 0 <= port < AUX_PORT_COUNT for port in route)
        for route in routes
    ):
        raise ValueError("ungültige Aux-Verbindung")
    aux_order(routes)
    controls["aux_routes"] = [list(route) for route in sorted(set(map(tuple, routes)))]


def db_peak(linear):
    return round(min(MAX_DB, max(MIN_DB, 20 * math.log10(max(linear, 0.001)))), 1)


def amplitude(db):
    return 10 ** (db / 20)


def make_port(port_id, label, group, *, own=False, physical=False):
    return {"id": port_id, "label": label, "group": group, "own": own, "physical": physical}


def strip_port_names(strip):
    port_id, label = strip["id"], strip["name"]
    if strip["format"] == "mono":
        return [(port_id, label)]
    return [(port_id + side, f"{label} {side}") for side in "LR"]


def aux_ports(auxes, client=None):
    sources, destinations = [], []
    for bus, aux in enumerate(auxes):
        for side_index, side in enumerate("LR"):
            index = 2 * bus + side_index
            if client:
                output_id = f"{client}:Aux {bus + 1} {side}"
                input_id = f"{client}:Aux {bus + 1} Return {side}"
            else:
                output_id = f"{aux['id']}{side}"
                input_id = f"{aux['id']}Return{side}"
            sources.append({
                **make_port(output_id, f"{aux['name']} {side}", APP_NAME, own=True),
                "auxPort": index,
            })
            destinations.append({
                **make_port(input_id, f"{aux['name']} Return {side}", APP_NAME, own=True),
                "auxPort": index,
            })
    return sources, destinations


def patchichi_scene(graph):
    def unique_label(label, fallback, used):
        # A colon at the start of a line is a directive in the scene editor.
        base = " ".join(label.replace(":", " · ").replace("\0", "").split()) or fallback
        name = base
        suffix = 2
        while name in used:
            name = f"{base} ({suffix})"
            suffix += 1
        used.add(name)
        return name

    groups = {}
    group_names = set()
    names = {}
    for direction, key in (("OUTPUT", "sources"), ("INPUT", "destinations")):
        for port in graph[key]:
            group_key = (port["group"], port["own"])
            if group_key not in groups:
                groups[group_key] = (unique_label(port["group"], "Audio", group_names), set(), [])
            group, used, ports = groups[group_key]
            label = unique_label(port["label"], "Anschluss", used)
            ports.append((direction, label, port["physical"]))
            names[direction, port["id"]] = f"{group}:{label}"

    columns = {"OUTPUT": -275, "INPUT|OUTPUT": 0, "INPUT": 275}
    next_y = dict.fromkeys(columns, -220)

    def place(column, count):
        y = next_y[column]
        next_y[column] += 42 + 21 * count
        return {"pos": [columns[column], y], "layout_mode": "WIDE" if column == "INPUT|OUTPUT" else "TALL"}

    blocks = []
    positions = {}
    # Give the RackMixer box the first slot in the center column.
    for group_key in sorted(groups, key=lambda key: not key[1]):
        group, _, ports = groups[group_key]
        lines = [f"::{group}"]
        counts = {"OUTPUT": 0, "INPUT": 0}
        previous = None
        for direction, label, physical in ports:
            flag = "PHYSICAL" if physical else "~PHYSICAL"
            directive = f":AUDIO:{direction}:{flag}"
            if directive != previous:
                lines.append(directive)
                previous = directive
            lines.append(label)
            counts[direction] += 1
        blocks.append("\n".join(lines))
        sides = [direction for direction, count in counts.items() if count]
        if any(physical for _, _, physical in ports):
            positions[group] = {direction: place(direction, counts[direction]) for direction in sides}
        else:
            column = sides[0] if len(sides) == 1 else "INPUT|OUTPUT"
            positions[group] = {"INPUT|OUTPUT": place(column, max(counts.values()))}

    connections = []
    for source, destination in sorted(graph["connections"]):
        output = names.get(("OUTPUT", source))
        input_port = names.get(("INPUT", destination))
        if output and input_port:
            connections.append([output, input_port])
    return {
        "VERSION": [0, 3],
        "editor_text": "\n\n".join(blocks),
        "connections": connections,
        "views": [{"index": 1, "default_port_types": "ALL", "ALL": positions}],
    }


MASTER_STRIP = {"id": "master", "name": "Master", "format": "stereo"}


class DemoAudio:
    sample_rate = 48000
    buffer_size = 256

    def __init__(self, controls, restored_connections):
        self.forced_rate = 0
        source_specs = (
            ("mic1", "Mic 1", "Audiointerface"),
            ("mic2", "Mic 2", "Audiointerface"),
            ("line1", "Line 1", "Audiointerface"),
            ("line2", "Line 2", "Audiointerface"),
            ("systemL", "System L", "System"),
            ("systemR", "System R", "System"),
            ("synthL", "Synth L", "Synthesizer"),
            ("synthR", "Synth R", "Synthesizer"),
            ("drumsL", "Drums L", "Drummachine"),
            ("drumsR", "Drums R", "Drummachine"),
            ("returnL", "Return L", "Effekt-Return"),
            ("returnR", "Return R", "Effekt-Return"),
        )
        self.external_sources = [
            make_port(port_id, label, group, physical=group == "Audiointerface")
            for port_id, label, group in source_specs
        ]
        self.playback = [
            make_port(f"playback{side}", f"Playback {side}", "Audiointerface", physical=True) for side in "LR"
        ]
        self.output_levels = {}
        initial = {
            ("mic1", "ch1L"), ("mic1", "ch1R"),
            ("systemL", "ch2L"), ("systemR", "ch2R"),
            ("synthL", "ch3L"), ("synthR", "ch3R"),
            ("line1", "ch4L"), ("line1", "ch4R"),
            ("drumsL", "ch5L"), ("drumsR", "ch5R"),
            ("returnL", "ch6L"), ("returnR", "ch6R"),
            ("masterL", "playbackL"), ("masterR", "playbackR"),
        }
        self.connections = set()
        graph = self.graph(controls)
        source_ids = {port["id"] for port in graph["sources"]}
        destination_ids = {port["id"] for port in graph["destinations"]}
        self.connections = {
            (source, destination)
            for source, destination in (initial if restored_connections is None else restored_connections)
            if source in source_ids and destination in destination_ids
        }

    def graph(self, controls):
        aux_outputs, aux_inputs = aux_ports(controls["auxes"])
        inputs = [
            make_port(port_id, label, APP_NAME, own=True)
            for channel in controls["channels"]
            for port_id, label in strip_port_names(channel)
        ]
        outputs = [
            make_port(port_id, label, APP_NAME, own=True)
            for strip in [MASTER_STRIP, *controls["outputs"]]
            for port_id, label in strip_port_names(strip)
        ]
        return {
            "sources": self.external_sources + outputs + aux_outputs,
            "destinations": inputs + aux_inputs + self.playback,
            "connections": self.connections,
        }

    def meters(self, controls):
        seconds = time.monotonic()
        levels = self.output_levels | {
            port["id"]: amplitude(-13 - 9 * (0.5 + 0.5 * math.sin(seconds * (3 + index * 0.09) + index)))
            for index, port in enumerate(self.external_sources)
        }
        inputs = dict.fromkeys(
            (port_id for channel in controls["channels"] for port_id, _ in strip_port_names(channel)), 0.0
        )
        aux_outputs, aux_inputs = aux_ports(controls["auxes"])
        inputs.update(dict.fromkeys((port["id"] for port in aux_inputs), 0.0))
        for source, destination in self.connections:
            if destination in inputs:
                inputs[destination] += levels.get(source, 0.0)
        channel_peaks = []
        pre_fader_peaks = []
        channel_levels = {}
        pre_fader_levels = {}
        solo_active = any(channel["solo"] for channel in controls["channels"])
        for channel in controls["channels"]:
            audible = not channel["mute"] and (channel["solo"] or not solo_active)
            fader = amplitude(channel["gain"]) if audible else 0
            mono = channel["format"] == "mono"
            samples = [inputs[port_id] for port_id, _ in strip_port_names(channel)]
            pre_fader_peaks.append(samples)
            pre_fader_levels[channel["id"]] = (samples[0], samples[-1])
            left = samples[0] * fader * (1 - max(0, channel["pan"]))
            right = samples[-1] * fader * (1 + min(0, channel["pan"]))
            channel_levels[channel["id"]] = (left, right)
            channel_peaks.append([max(left, right)] if mono else [left, right])

        def bus_peaks(bus, assigned, pre_inputs=()):
            gain = 0 if bus["mute"] else amplitude(bus["gain"])
            levels = [pre_fader_levels[channel_id] if channel_id in pre_inputs else channel_levels[channel_id]
                      for channel_id in assigned]
            left = sum(pair[0] for pair in levels) * gain
            right = sum(pair[1] for pair in levels) * gain
            return [(left + right) / 2] if bus["format"] == "mono" else [left, right]

        master = {**MASTER_STRIP, **controls["master"]}
        master_peaks = bus_peaks(master, channel_levels)
        output_peaks = [bus_peaks(bus, bus["inputs"], controls["pre_routes"].get(bus["id"], ()))
                        for bus in controls["outputs"]]
        aux_peaks = [
            [
                inputs[aux_inputs[2 * bus + side]["id"]] + sum(
                    channel_levels[channel["id"]][side] * amplitude(channel["sends"][bus])
                    for channel in controls["channels"] if channel["sends"][bus] > MIN_DB
                )
                for side in range(2)
            ]
            for bus in range(AUX_COUNT)
        ]
        for output, peaks in zip([master, *controls["outputs"]], [master_peaks, *output_peaks]):
            for bus, send in enumerate(output["sends"]):
                if send > MIN_DB:
                    gain = amplitude(send)
                    aux_peaks[bus][0] += peaks[0] * gain
                    aux_peaks[bus][1] += peaks[-1] * gain
        aux_routes = controls["aux_routes"]
        for bus in aux_order(aux_routes):
            aux = controls["auxes"][bus]
            gain = 0 if aux["mute"] else amplitude(aux["gain"])
            aux_peaks[bus] = [peak * gain for peak in aux_peaks[bus]]
            for source, target in aux_routes:
                if source // 2 == bus:
                    aux_peaks[target // 2][target % 2] += aux_peaks[bus][source % 2]
        self.output_levels = {
            port_id: min(peak, amplitude(MAX_DB))
            for bus, peaks in zip([master, *controls["outputs"]], [master_peaks, *output_peaks])
            for (port_id, _), peak in zip(strip_port_names(bus), peaks)
        }
        self.output_levels.update({
            port["id"]: min(aux_peaks[index // 2][index % 2], amplitude(MAX_DB))
            for index, port in enumerate(aux_outputs)
        })
        return {"channels": channel_peaks, "pre_channels": pre_fader_peaks, "master": master_peaks,
                "outputs": output_peaks, "auxes": aux_peaks}


class Mixer:
    def __init__(self, force_demo, session, download=None, installer=None):
        self.lock = threading.Lock()
        self.message = ""
        self.engine = None
        self.demo = None
        self.slots = {}
        self.fx_workers = {}
        self.fx_errors = {}
        self.catalog = EffectCatalog()
        self.download = download
        self.installer = installer
        self.graph_cache = None
        self.graph_time = 0.0
        self.rate_control = None
        self.session = session
        self.controls = None
        self.xruns_before_reconnect = 0
        self.reconnect_at = None
        self.controls_before_disconnect = None
        default_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "klangpult"
        self.live_session = session or default_dir / "session.json"
        if not force_demo:
            try:
                self.connect_audio()
                return
            except AudioError as error:
                print(f"{APP_NAME}: {error}", file=sys.stderr)
                self.message = f"JACK ist nicht verfügbar. {APP_NAME} läuft im Demo-Modus."
                self.session = session or default_dir / "demo.json"
                self.reconnect_at = time.monotonic() + JACK_RETRY_SECONDS
        self.controls, connections = load_session(self.session, demo=True)
        self.demo = DemoAudio(self.controls, connections)

    def connect_audio(self):
        engine = AudioEngine(initial_channels=False)
        previous_controls, previous_session = self.controls, self.session
        self.controls = self.controls_before_disconnect
        if self.controls is None:
            self.controls, _ = load_session(self.live_session, demo=False)
        self.engine = engine
        self.session = self.live_session
        try:
            for key in STRIP_GROUPS:
                for strip in self.controls[key]:
                    self.register_native_strip(key, strip)
            engine.set_aux_routes(self.controls["aux_routes"])
            self.apply_controls()
        except AudioError:
            engine.close()
            self.engine = None
            self.slots.clear()
            self.controls, self.session = previous_controls, previous_session
            raise
        self.demo = None
        self.controls_before_disconnect = None
        self.reconnect_at = None
        self.graph_cache = None
        self.message = ""
        self.rate_control = SampleRateControl(engine)
        for strip_id, rack in self.controls["effects"].items():
            if not rack["bypass"]:
                try:
                    self.apply_rack(strip_id, rack)
                except (AudioError, OSError) as error:
                    self.fx_errors[strip_id] = str(error)

    def close(self):
        with self.lock:
            self.reconnect_at = None
            if self.engine:
                self.engine.close()
            self.stop_effects()

    def check_engine(self, *, reconnect=False):
        if self.engine and not self.engine.alive:
            self.xruns_before_reconnect += self.engine.xruns
            self.engine.close()
            self.stop_effects()
            self.engine = None
            self.rate_control = None
            self.slots.clear()
            self.controls_before_disconnect = self.controls
            self.demo = DemoAudio(self.controls, None)
            self.session = None
            self.message = "Die JACK-Verbindung wurde getrennt. Der Verbindungsversuch wird wiederholt."
            self.reconnect_at = time.monotonic() + JACK_RETRY_SECONDS
        if reconnect and self.reconnect_at is not None and time.monotonic() >= self.reconnect_at:
            try:
                self.connect_audio()
            except AudioError:
                self.reconnect_at = time.monotonic() + JACK_RETRY_SECONDS

    def apply_controls(self):
        for channel in self.controls["channels"]:
            slot = self.slots[channel["id"]]
            self.engine.set_channel(
                slot, channel["gain"], channel["pan"], channel["mute"], channel["solo"]
            )
            self.engine.set_channel_eq(slot, channel["eq"])
            self.engine.set_aux_sends(slot, channel["sends"])
        master = self.controls["master"]
        self.engine.set_master(master["gain"], master["mute"])
        self.engine.set_aux_sends(MAX_OUTPUTS, master["sends"], output=True)
        for output in self.controls["outputs"]:
            self.apply_output(output)
        for index, aux in enumerate(self.controls["auxes"]):
            self.engine.set_aux(index, aux["gain"], aux["mute"])

    def apply_output(self, output):
        output_id = output["id"]
        slot = self.slots[output_id]
        assigned = [self.slots[channel_id] for channel_id in output["inputs"]]
        pre_inputs = [self.slots[channel_id] for channel_id in self.controls["pre_routes"].get(output_id, ())]
        self.engine.set_output(slot, output["gain"], output["mute"], assigned, pre_inputs=pre_inputs)
        self.engine.set_aux_sends(slot, output["sends"], output=True)

    def effect_target(self, strip_id):
        if strip_id == "master":
            return (3, 0)
        for kind, group in enumerate(("channels", "outputs", "auxes")):
            for index, strip in enumerate(self.controls[group]):
                if strip["id"] == strip_id:
                    return (kind, self.slots[strip_id] if self.engine and kind < 2 else index)
        raise RequestError("Unbekannter Kanal.")

    def apply_rack(self, strip_id, rack, *, rebuild=True):
        target = self.effect_target(strip_id)
        previous = self.fx_workers.get(strip_id)
        worker = previous
        if not rack["plugins"]:
            worker = None
        elif rebuild or (not rack["bypass"] and (not worker or not worker.alive)):
            if previous:
                previous.save()
            state_dir = self.session.parent / f"{self.session.name}.fx"
            worker = EffectRack(self.engine, rack["plugins"], state_dir)
        try:
            self.engine.bind_fx(target, worker.fd if worker and not rack["bypass"] else -1)
        except AudioError:
            if worker and worker is not previous:
                worker.close()
            raise
        if worker:
            self.fx_workers[strip_id] = worker
        else:
            self.fx_workers.pop(strip_id, None)
        self.fx_errors.pop(strip_id, None)
        if previous and previous is not worker:
            previous.close()

    def stop_effects(self):
        for worker in self.fx_workers.values():
            worker.close()
        self.fx_workers.clear()
        self.fx_errors.clear()

    def present_effects(self):
        effects = {}
        for strip_id, rack in self.controls["effects"].items():
            worker = self.fx_workers.get(strip_id)
            if self.engine and worker and not worker.alive:
                self.engine.bind_fx(self.effect_target(strip_id))
                worker.close()
                self.fx_workers.pop(strip_id)
                self.fx_errors[strip_id] = "Der Plugin-Prozess wurde beendet. Das trockene Signal läuft weiter."
            effects[strip_id] = {
                "plugins": [public_plugin(plugin) for plugin in rack["plugins"]],
                "bypass": rack["bypass"],
                "error": self.fx_errors.get(strip_id, ""),
            }
        return effects

    def update_effects(self, payload):
        strip_id, action = payload.get("id"), payload.get("action")
        if not isinstance(strip_id, str):
            raise RequestError("Unbekannter Kanal.")
        self.effect_target(strip_id)
        effects = self.controls["effects"].copy()
        rack = effects.get(strip_id, {"plugins": [], "bypass": False})
        plugins = rack["plugins"].copy()
        bypass = rack["bypass"]
        if action == "add":
            if len(plugins) >= MAX_EFFECTS:
                raise RequestError(f"Pro Insert-Kette sind bis zu {MAX_EFFECTS} Plugins möglich.")
            key = payload.get("pluginId")
            plugin = self.catalog.plugin(key, self.demo is not None) if isinstance(key, str) else None
            if plugin is None:
                raise RequestError("Unbekanntes Plugin. Aktualisiere die Plugin-Liste.")
            plugins.append(plugin)
        elif action in ("remove", "editor", "move"):
            index = payload.get("index")
            if type(index) is not int or not 0 <= index < len(plugins):
                raise RequestError("Unbekannter Insert-Slot.")
            if action == "editor":
                if self.demo:
                    return {"message": "Plugin-Fenster sind in der Desktop-Anwendung verfügbar."}
                if strip_id not in self.fx_workers or not self.fx_workers[strip_id].alive:
                    self.apply_rack(strip_id, rack)
                self.fx_workers[strip_id].editor(index)
                return
            if action == "move":
                position = payload.get("position")
                if type(position) is not int or not 0 <= position < len(plugins):
                    raise RequestError("Ungültige Insert-Position.")
                plugins.insert(position, plugins.pop(index))
            else:
                plugins.pop(index)
        elif action == "bypass" and isinstance(payload.get("bypass"), bool):
            bypass = payload["bypass"]
        elif action != "reload":
            raise RequestError("Unbekannte Effektaktion.")
        updated_rack = {"plugins": plugins, "bypass": bypass}
        if plugins:
            effects[strip_id] = updated_rack
        else:
            effects.pop(strip_id, None)
        updated = {**self.controls, "effects": effects}
        result = self.commit_topology(
            updated, strip_id, lambda: self.apply_rack(strip_id, updated_rack, rebuild=action != "bypass")
        )
        return {**result, "effects": self.present_effects()}

    def register_native_strip(self, key, strip):
        register = self.engine.add_channel if key == "channels" else self.engine.add_output
        number = strip_number(strip["id"], STRIP_GROUPS[key][0])
        self.slots[strip["id"]] = register(strip["format"], number=number)

    def unregister_native_strip(self, key, strip):
        remove = self.engine.remove_channel if key == "channels" else self.engine.remove_output
        remove(self.slots[strip["id"]])
        del self.slots[strip["id"]]

    def graph(self, *, refresh=False):
        if self.demo:
            return self.with_aux_routes(self.demo.graph(self.controls))
        now = time.monotonic()
        if refresh or self.graph_cache is None or now - self.graph_time > 0.5:
            raw_graph = self.engine.graph()
            names = {
                f"{prefix} {strip_number(strip['id'], STRIP_GROUPS[key][0])}{suffix}": strip["name"] + suffix
                for key, prefix in (("channels", "Channel"), ("outputs", "Output"))
                for strip in self.controls[key]
                for suffix in ((" L", " R") if strip["format"] == "stereo" else ("",))
            }
            aux_outputs, aux_inputs = aux_ports(self.controls["auxes"], self.engine.client_name)
            auxiliary = {port["id"]: port for port in [*aux_outputs, *aux_inputs]}
            self.graph_cache = {
                "sources": [auxiliary.get(port["id"]) or self.present_port(port, names) for port in raw_graph["sources"]],
                "destinations": [
                    auxiliary.get(port["id"]) or self.present_port(port, names) for port in raw_graph["destinations"]
                ],
                "connections": raw_graph["connections"],
            }
            self.graph_time = now
        return self.with_aux_routes(self.graph_cache)

    def with_aux_routes(self, graph):
        if not self.controls["aux_routes"]:
            return graph
        sources = {port["auxPort"]: port["id"] for port in graph["sources"] if "auxPort" in port}
        destinations = {port["auxPort"]: port["id"] for port in graph["destinations"] if "auxPort" in port}
        routes = set(map(tuple, graph["connections"]))
        routes.update(
            (sources[source], destinations[target]) for source, target in self.controls["aux_routes"]
            if source in sources and target in destinations
        )
        return {**graph, "connections": routes}

    def patchichi_export(self):
        with self.lock:
            self.check_engine()
            scene = patchichi_scene(self.graph(refresh=True))
        return (json.dumps(scene, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    @staticmethod
    def present_port(port, names):
        name = names.get(port["name"], port["name"]) if port["own"] else port["name"]
        group = APP_NAME if port["own"] else port["group"]
        return make_port(port["id"], name, group, own=port["own"], physical=port["physical"])

    def present_strips(self, key, meters, pre_meters=None):
        strips = []
        for index, strip in enumerate(self.controls[key]):
            slot = self.slots[strip["id"]] if self.engine else index
            snapshot = {
                **strip,
                **self.controls["appearance"].get(strip["id"], {}),
                "peak": [db_peak(peak) for peak in meters[slot]],
            }
            if pre_meters is not None:
                snapshot["prePeak"] = [db_peak(peak) for peak in pre_meters[slot]]
            if key == "outputs":
                snapshot["preInputs"] = self.controls["pre_routes"].get(strip["id"], [])
            strips.append(snapshot)
        return strips

    def state(self):
        with self.lock:
            self.check_engine(reconnect=True)
            audio = self.engine or self.demo
            meters = audio.meters() if self.engine else self.demo.meters(self.controls)
            graph = self.graph()
            response = {
                "mode": "jack" if self.engine else "demo",
                "sampleRate": audio.sample_rate,
                "bufferSize": audio.buffer_size,
                "dspLoad": self.engine.dsp_load if self.engine else None,
                "xruns": self.xruns_before_reconnect + self.engine.xruns if self.engine else None,
                "stripOrder": mixer_order(self.controls),
                "limits": {"channels": MAX_CHANNELS, "outputs": MAX_OUTPUTS},
                "channels": self.present_strips("channels", meters["channels"], meters["pre_channels"]),
                "outputs": self.present_strips("outputs", meters["outputs"]),
                "auxes": [
                    {**aux, **self.controls["appearance"].get(aux["id"], {}),
                     "peak": [db_peak(peak) for peak in levels]}
                    for aux, levels in zip(self.controls["auxes"], meters["auxes"])
                ],
                "master": {
                    **self.controls["master"], "format": "stereo",
                    **self.controls["appearance"].get("master", {}),
                    "peak": [db_peak(peak) for peak in meters["master"]],
                },
                "effects": self.present_effects(),
                "sources": graph["sources"],
                "destinations": graph["destinations"],
                "connections": [
                    {"source": source, "destination": destination}
                    for source, destination in sorted(graph["connections"])
                ],
            }
            if self.message:
                response["backendMessage"] = self.message
            if self.download:
                response["downloadUrl"] = "/download/klangpult.zip"
            if self.installer:
                response["installerUrl"] = "/download/klangpult.deb"
            return response

    def audio_settings(self):
        with self.lock:
            self.check_engine()
            if self.demo:
                return {
                    "mode": "demo",
                    "sampleRate": self.demo.sample_rate,
                    "forcedRate": self.demo.forced_rate,
                    "rates": STANDARD_RATES,
                    "canChange": True,
                    "devices": [],
                    "message": "Die Abtastrate wird in der Demo simuliert.",
                }
            control = self.rate_control
        return control.status()

    def update_rate(self, payload):
        rate = payload.get("rate")
        if payload.keys() != {"rate"} or type(rate) is not int or rate not in (0, *STANDARD_RATES):
            raise RequestError("Wähle eine verfügbare Abtastrate oder Automatisch.")
        with self.lock:
            self.check_engine()
            if self.demo:
                self.demo.forced_rate = rate
                self.demo.sample_rate = rate or DemoAudio.sample_rate
                return {
                    "sampleRate": self.demo.sample_rate,
                    "forcedRate": rate,
                    "pending": False,
                    "message": "Die Abtastrate wird in der Demo simuliert.",
                }
            control = self.rate_control
        # PipeWire may apply the rate on a later audio cycle. Leave mixer controls available.
        return control.set_rate(rate)

    def update(self, route, payload):
        if route == "/api/audio/rate":
            return self.update_rate(payload)
        with self.lock:
            self.check_engine()
            if route == "/api/audio/xruns/reset":
                if payload:
                    raise RequestError("Zum Zurücksetzen des XRun-Zählers sind keine Daten erforderlich.")
                if not self.engine:
                    raise AudioError("Es besteht keine JACK-Verbindung.")
                self.engine.reset_xruns()
                self.xruns_before_reconnect = 0
                return
            if route == "/api/patch":
                self.update_patch(payload)
                return
            if route == "/api/channels":
                return self.add_strip(payload)
            if route == "/api/channel/remove":
                return self.remove_strip(payload)
            if route == "/api/mixer/order":
                return self.move_strip(payload)
            if route == "/api/routing/input":
                return self.update_input_routing(payload)
            if route == "/api/effects":
                return self.update_effects(payload)
            updated = self.controls.copy()
            appearance_patch = {key: payload.pop(key) for key in APPEARANCE_KEYS & payload.keys()}
            if "meterPre" in appearance_patch and route != "/api/channel":
                raise RequestError("Die Pre-Fader-Anzeige ist für Eingangskanäle verfügbar.")
            audio_change = bool(payload.keys() - {"id"})
            if route == "/api/master":
                strip_id = "master"
                if payload or not appearance_patch:
                    updated["master"] = changed_controls(self.controls["master"], payload)
            else:
                key = {"/api/output": "outputs", "/api/aux": "auxes"}.get(route, "channels")
                strip_id = payload.pop("id", None)
                index = next(
                    (i for i, strip in enumerate(self.controls[key]) if strip["id"] == strip_id),
                    None,
                )
                if index is None:
                    raise RequestError("Unbekannte Spur.")
                if payload or not appearance_patch:
                    channel_ids = {channel["id"] for channel in self.controls["channels"]}
                    updated[key] = self.controls[key].copy()
                    updated[key][index] = changed_controls(updated[key][index], payload, channel_ids)
            if appearance_patch:
                appearance = self.controls["appearance"].copy()
                style = changed_appearance(appearance.get(strip_id, {}), appearance_patch)
                if style:
                    appearance[strip_id] = style
                else:
                    appearance.pop(strip_id, None)
                updated["appearance"] = appearance
            if route == "/api/output" and "inputs" in payload:
                updated["pre_routes"] = prune_pre_routes(updated["pre_routes"], updated["outputs"])
            if updated != self.controls:
                save_session(self.session, updated, self.demo.connections if self.demo else None)
                self.controls = updated
                if self.engine and audio_change:
                    self.apply_controls()
                    if "name" in payload:
                        self.graph_cache = None
            if route == "/api/output" and "inputs" in payload:
                return {"preInputs": updated["pre_routes"].get(strip_id, [])}

    def update_input_routing(self, payload):
        channel_id = payload.get("id")
        routes = payload.get("routes")
        outputs = self.controls["outputs"]
        if payload.keys() != {"id", "routes"} or not isinstance(routes, dict) or not routes:
            raise RequestError("Wähle die Signalquelle für mindestens einen Ausgang.")
        if not any(channel["id"] == channel_id for channel in self.controls["channels"]):
            raise RequestError("Der Eingangskanal ist nicht mehr verfügbar.")
        if routes.keys() - {output["id"] for output in outputs}:
            raise RequestError("Mindestens ein gewählter Ausgang ist nicht mehr verfügbar.")
        if any(mode not in ("off", "pre", "post") for mode in routes.values()):
            raise RequestError("Wähle Aus, Pre-Fader oder Post-Fader.")

        def membership(sources, enabled):
            if enabled:
                return sources if channel_id in sources else [*sources, channel_id]
            return [source for source in sources if source != channel_id]

        updated_outputs = []
        pre_routes = self.controls["pre_routes"].copy()
        assignments = {}
        for output in outputs:
            output_id = output["id"]
            if output_id in routes:
                mode = routes[output_id]
                inputs = membership(output["inputs"], mode != "off")
                pre_inputs = membership(pre_routes.get(output_id, []), mode == "pre")
                if pre_inputs:
                    pre_routes[output_id] = pre_inputs
                else:
                    pre_routes.pop(output_id, None)
                output = {**output, "inputs": inputs}
                assignments[output_id] = {"inputs": inputs, "preInputs": pre_inputs}
            updated_outputs.append(output)

        updated = {**self.controls, "outputs": updated_outputs, "pre_routes": pre_routes}
        if updated != self.controls:
            save_session(self.session, updated, self.demo.connections if self.demo else None)
            self.controls = updated
            if self.engine:
                for output in updated_outputs:
                    if output["id"] in assignments:
                        self.apply_output(output)
        return {"assignments": assignments}

    def move_strip(self, payload):
        side = payload.get("side")
        if payload.keys() != {"id", "target", "side"} or side not in ("before", "after"):
            raise RequestError("Wähle eine Position für den Kanalzug.")
        strip_id, target = payload["id"], payload["target"]
        order = mixer_order(self.controls)
        if strip_id not in order or target not in order or strip_id == target:
            raise RequestError("Die beiden Kanalzüge müssen im Mischpult verfügbar sein.")
        updated_order = order.copy()
        updated_order.remove(strip_id)
        position = updated_order.index(target) + (1 if side == "after" else 0)
        updated_order.insert(position, strip_id)
        if updated_order != order:
            updated = {**self.controls, "strip_order": updated_order}
            save_session(self.session, updated, self.demo.connections if self.demo else None)
            self.controls = updated
        return {"stripOrder": updated_order}

    def add_strip(self, payload):
        kind = payload.get("type")
        audio_format = payload.get("format", "stereo")
        if payload.keys() - {"type", "format", "name"} or kind not in ("input", "output"):
            raise RequestError("Wähle Eingang oder Ausgang.")
        if audio_format not in FORMATS:
            raise RequestError("Wähle Mono oder Stereo.")
        key = "channels" if kind == "input" else "outputs"
        _, _, limit, counter = STRIP_GROUPS[key]
        number = self.controls[counter]
        if len(self.controls[key]) >= limit:
            raise RequestError("Die maximale Anzahl dieser Kanäle ist erreicht.")
        if number > MAX_PORT_NUMBER:
            raise RequestError("Für diesen Kanaltyp ist keine weitere Portnummer verfügbar.")
        strip = new_strip(key, number, audio_format)
        if "name" in payload:
            strip = changed_controls(strip, {"name": payload["name"]})
        updated = {**self.controls, key: [*self.controls[key], strip], counter: number + 1}
        if self.controls["strip_order"]:
            updated["strip_order"] = [*mixer_order(self.controls), strip["id"]]
        return self.commit_topology(updated, strip["id"], lambda: self.register_native_strip(key, strip))

    def remove_strip(self, payload):
        strip_id = payload.get("id")
        if payload.keys() != {"id"} or not isinstance(strip_id, str):
            raise RequestError("Wähle einen Kanal zum Entfernen.")
        if strip_id == "master":
            raise RequestError("Der Stereo-Master ist fest im Mischpult integriert.")
        key = "outputs" if strip_id.startswith("out") else "channels"
        strip = next((item for item in self.controls[key] if item["id"] == strip_id), None)
        if strip is None:
            raise RequestError("Dieser Kanal ist nicht mehr verfügbar.")
        updated = {**self.controls, key: [item for item in self.controls[key] if item["id"] != strip_id]}
        updated["effects"] = {target: rack for target, rack in self.controls["effects"].items() if target != strip_id}
        updated["appearance"] = {target: style for target, style in self.controls["appearance"].items() if target != strip_id}
        updated["strip_order"] = [target for target in self.controls["strip_order"] if target != strip_id]
        if key == "channels":
            updated["outputs"] = [
                {**output, "inputs": [channel_id for channel_id in output["inputs"] if channel_id != strip_id]}
                for output in self.controls["outputs"]
            ]
        updated["pre_routes"] = prune_pre_routes(self.controls["pre_routes"], updated["outputs"])
        connections = None
        if self.demo:
            ports = {port_id for port_id, _ in strip_port_names(strip)}
            connections = {
                (source, destination) for source, destination in self.demo.connections
                if source not in ports and destination not in ports
            }
        result = self.commit_topology(
            updated, strip_id, lambda: self.unregister_native_strip(key, strip), connections
        )
        worker = self.fx_workers.pop(strip_id, None)
        self.fx_errors.pop(strip_id, None)
        if worker:
            worker.close()
        return result

    def commit_topology(self, updated, strip_id, change_native, connections=None):
        if self.demo and connections is None:
            connections = self.demo.connections
        temporary = stage_session(self.session, updated, connections)
        result = {"id": strip_id}
        try:
            if self.engine:
                change_native()
            if temporary:
                try:
                    temporary.replace(self.session)
                except OSError as error:
                    if not self.engine:
                        raise
                    print(f"{APP_NAME}: {error}", file=sys.stderr)
                    result["warning"] = "Die Änderung ist aktiv. Die Sitzung konnte nicht gespeichert werden."
            self.controls = updated
            self.graph_cache = None
            if self.demo:
                self.demo.connections = connections
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
        return result

    def update_patch(self, payload):
        if payload.keys() != {"source", "destination", "connected"}:
            raise RequestError("Für eine Verbindung sind Quelle und Ziel erforderlich.")
        source, destination, connected = payload["source"], payload["destination"], payload["connected"]
        if not isinstance(source, str) or not isinstance(destination, str) or not isinstance(connected, bool):
            raise RequestError("Ungültige Patch-Verbindung.")
        graph = self.graph(refresh=True)
        source_port = next((port for port in graph["sources"] if port["id"] == source), None)
        destination_port = next((port for port in graph["destinations"] if port["id"] == destination), None)
        if source_port is None:
            raise RequestError("Die Quelle ist nicht mehr verfügbar.")
        if destination_port is None:
            raise RequestError("Das Ziel ist nicht mehr verfügbar.")
        if (source, destination) in map(tuple, graph["connections"]):
            if connected:
                return
        elif not connected:
            return
        if "auxPort" in source_port and "auxPort" in destination_port:
            route = [source_port["auxPort"], destination_port["auxPort"]]
            if connected or route in self.controls["aux_routes"]:
                self.update_aux_patch(route, connected)
                return
        if self.engine:
            action = self.engine.connect if connected else self.engine.disconnect
            try:
                action(source, destination)
            finally:
                self.graph_cache = None
        else:
            connections = self.demo.connections.copy()
            action = connections.add if connected else connections.discard
            action((source, destination))
            save_session(self.session, self.controls, connections)
            self.demo.connections = connections

    def update_aux_patch(self, route, connected):
        routes = self.controls["aux_routes"].copy()
        if connected:
            routes.append(route)
        else:
            routes.remove(route)
        try:
            aux_order(routes)
        except CycleError as error:
            raise RequestError("Die Verbindung würde eine Rückkopplung zwischen Aux-Wegen erzeugen.") from error
        updated = {**self.controls, "aux_routes": routes}
        save_session(self.session, updated, self.demo.connections if self.demo else None)
        self.controls = updated
        if self.engine:
            self.engine.set_aux_routes(routes)


class ControlHandler(BaseHTTPRequestHandler):
    STATIC_FILES = {
        "/": "index.html",
        "/index.html": "index.html",
        "/app.js": "app.js",
        "/mixer.js": "mixer.js",
        "/patchbay.js": "patchbay.js",
        "/styles.css": "styles.css",
        "/windows.js": "windows.js",
    }
    STATIC_TYPES = {
        ".css": "text/css; charset=utf-8",
        ".html": "text/html; charset=utf-8",
        ".ico": "image/x-icon",
        ".js": "text/javascript; charset=utf-8",
        ".json": "application/json",
        ".png": "image/png",
        ".svg": "image/svg+xml",
        ".woff2": "font/woff2",
    }
    UPDATE_ROUTES = {
        "/api/audio/rate", "/api/audio/xruns/reset", "/api/aux", "/api/channel", "/api/channel/remove", "/api/channels",
        "/api/effects", "/api/master", "/api/mixer/order", "/api/output", "/api/patch",
        "/api/routing/input",
    }

    def send_data(self, status, content_type, data, *, filename=None, head=False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.server.local_only:
            self.send_header("Content-Security-Policy", "frame-ancestors 'self'")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        if not head:
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def send_json(self, status, data):
        self.send_data(status, "application/json; charset=utf-8", json.dumps(data).encode())

    def valid_host(self):
        host = self.headers.get("Host", "").partition(":")[0].lower()
        return not self.server.local_only or host in ("127.0.0.1", "localhost")

    def read_route(self, *, head=False):
        if not self.valid_host():
            self.send_data(403, "text/plain; charset=utf-8", b"Dieser Host ist nicht erlaubt.", head=head)
            return
        route = self.path.partition("?")[0]
        if route == "/api/effects/catalog" and not head:
            mixer = self.server.mixer
            self.send_json(200, mixer.catalog.state(mixer.demo is not None, self.path.endswith("?refresh=1")))
            return
        if route in ("/api/state", "/api/audio/settings") and not head:
            try:
                mixer = self.server.mixer
                result = mixer.state() if route == "/api/state" else mixer.audio_settings()
                self.send_json(200, result)
            except (AudioError, SampleRateError) as error:
                self.send_json(503, {"error": str(error)})
            return
        download = self.server.mixer.download
        if route == "/download/klangpult.zip" and download and download.is_file():
            self.send_data(200, "application/zip", download.read_bytes(), filename=download.name, head=head)
            return
        installer = self.server.mixer.installer
        if route == "/download/klangpult.deb" and installer and installer.is_file():
            self.send_data(
                200, "application/vnd.debian.binary-package", installer.read_bytes(),
                filename=installer.name, head=head,
            )
            return
        if route == "/download/rackmixer.patchichi.json":
            try:
                scene = self.server.mixer.patchichi_export()
            except AudioError as error:
                self.send_data(503, "text/plain; charset=utf-8", str(error).encode("utf-8"), head=head)
            else:
                self.send_data(200, "application/json; charset=utf-8", scene,
                               filename="RackMixer.patchichi.json", head=head)
            return
        static_file = self.STATIC_FILES.get(route)
        if static_file is not None:
            directory = ROOT / "web"
            asset = (directory / static_file).resolve()
            if asset.is_relative_to(directory) and asset.suffix in self.STATIC_TYPES and asset.is_file():
                self.send_data(200, self.STATIC_TYPES[asset.suffix], asset.read_bytes(), head=head)
                return
        self.send_data(404, "text/plain; charset=utf-8", b"Nicht gefunden.", head=head)

    def do_GET(self):
        self.read_route()

    def do_HEAD(self):
        self.read_route(head=True)

    def do_POST(self):
        if self.path not in self.UPDATE_ROUTES:
            self.send_json(404, {"error": "Unbekannte Aktion."})
            return
        if not self.valid_host() or self.headers.get("Sec-Fetch-Site") == "cross-site":
            self.send_json(403, {"error": "Diese Anfrage kommt von einer anderen Website."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096 or self.headers.get_content_type() != "application/json":
                raise RequestError("Erwartet wird eine JSON-Anfrage mit höchstens 4096 Bytes.")
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise RequestError("Erwartet wird ein JSON-Objekt.")
            result = self.server.mixer.update(self.path, payload)
        except (ValueError, UnicodeError) as error:
            message = str(error) if isinstance(error, RequestError) else "Ungültige JSON-Anfrage."
            self.send_json(400, {"error": message})
        except (AudioError, SampleRateError) as error:
            self.send_json(409, {"error": str(error)})
        except OSError as error:
            print(f"{APP_NAME}: {error}", file=sys.stderr)
            self.send_json(500, {"error": "Die Sitzung konnte nicht gespeichert werden."})
        else:
            self.send_json(200, {"ok": True, **(result or {})})

    def log_message(self, _format, *_args):
        # Meter polling produces several requests per second.
        return


def main():
    parser = argparse.ArgumentParser(description=f"{APP_NAME}, ein lokaler JACK-Mixer.")
    parser.add_argument("--demo", action="store_true", help="Patchbay und Pegel ohne Audio-Server simulieren.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind-Adresse, außerhalb von Loopback nur im Demo-Modus.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--session", type=Path, help="Pfad zur Sitzungsdatei.")
    parser.add_argument("--download", type=Path, help="ZIP-Archiv für die Download-Route im Demo-Modus.")
    parser.add_argument("--installer", type=Path, help="DEB-Paket für die Download-Route im Demo-Modus.")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if not args.demo and (args.host not in ("127.0.0.1", "localhost") or args.download or args.installer):
        parser.error("Eine öffentliche Bind-Adresse oder Download-Route erfordert --demo.")
    if args.download and not args.download.is_file():
        parser.error("Die Download-Datei existiert nicht.")
    if args.installer and (args.installer.suffix != ".deb" or not args.installer.is_file()):
        parser.error("Erwartet wird ein vorhandenes DEB-Paket.")
    mixer = Mixer(args.demo, args.session, args.download, args.installer)
    try:
        with ThreadingHTTPServer((args.host, args.port), ControlHandler) as server:
            server.mixer = mixer
            server.local_only = args.host in ("127.0.0.1", "localhost")
            host = "127.0.0.1" if args.host == "0.0.0.0" else args.host
            url = f"http://{host}:{server.server_port}/"
            mode = "JACK" if mixer.engine else "Demo"
            print(f"{APP_NAME} läuft unter {url} ({mode}). Beenden mit Strg+C.", flush=True)
            if not args.no_browser:
                threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
            server.serve_forever()
    except KeyboardInterrupt:
        print(f"\n{APP_NAME} beendet.")
    except OSError as error:
        parser.exit(1, f"{APP_NAME} konnte nicht gestartet werden: {error}\n")
    finally:
        mixer.close()


if __name__ == "__main__":
    main()
