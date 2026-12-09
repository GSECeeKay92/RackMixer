"""JACK graph control and access to the native real-time mixer."""

import ctypes as C
import errno
from graphlib import TopologicalSorter
from math import isfinite
from pathlib import Path
from threading import RLock

INITIAL_CHANNEL_COUNT = 6
CHANNEL_COUNT = INITIAL_CHANNEL_COUNT
MAX_CHANNELS = 24
MAX_OUTPUTS = 8
AUX_COUNT = 3
AUX_PORT_COUNT = AUX_COUNT * 2
AUDIO_TYPE = b"32 bit float mono audio"
IS_INPUT = 0x1
IS_OUTPUT = 0x2
IS_PHYSICAL = 0x4
NAME_VECTOR = C.POINTER(C.c_char_p)

# Order matches EqControl in equalizer.h. Frequencies are in Hz.
EQ_RULES = {
    "enabled": (True,),
    "highpass": (False,),
    "cutoff": (75, 20, 400),
    "lowHz": (80, 35, 450),
    "lowDb": (0, -15, 15),
    "lowMidHz": (400, 100, 2200),
    "lowMidDb": (0, -15, 15),
    "lowMidQ": (1.2, 0.4, 5),
    "highMidHz": (2500, 600, 8000),
    "highMidDb": (0, -15, 15),
    "highMidQ": (1.2, 0.4, 5),
    "highHz": (8000, 2000, 16000),
    "highDb": (0, -15, 15),
}
EQ_VECTOR = C.c_int * len(EQ_RULES)


def default_eq():
    return {key: rule[0] for key, rule in EQ_RULES.items()}


def changed_eq(previous, patch):
    if not isinstance(patch, dict) or not patch or patch.keys() - EQ_RULES.keys():
        raise ValueError("Unbekannte EQ-Einstellung.")
    updated = previous.copy()
    for key, value in patch.items():
        rule = EQ_RULES[key]
        if len(rule) == 1:
            if type(value) is not bool:
                raise ValueError("Ungültiger EQ-Schaltzustand.")
        else:
            if type(value) not in (int, float) or not rule[1] <= value <= rule[2]:
                raise ValueError(f"EQ-Wert außerhalb des Bereichs {rule[1]} bis {rule[2]}.")
            value = round(value) if key == "cutoff" or key.endswith("Hz") else round(value, 1)
        updated[key] = value
    return updated


class AudioError(RuntimeError):
    """The audio backend or a requested JACK route is unavailable."""


def _bind(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments


def _load_libraries():
    try:
        mixer = C.CDLL(str(Path(__file__).with_name("libklangpult.so")))
        jack = C.CDLL("libjack.so.0")
    except OSError as error:
        raise AudioError(f"Cannot load the JACK mixer: {error}") from error

    _bind(mixer, "klangpult_open", C.c_void_p, C.c_char_p, C.c_uint, C.c_char_p, C.c_size_t)
    _bind(mixer, "klangpult_close", None, C.c_void_p)
    _bind(mixer, "klangpult_client", C.c_void_p, C.c_void_p)
    _bind(mixer, "klangpult_alive", C.c_uint, C.c_void_p)
    _bind(mixer, "klangpult_sample_rate", C.c_uint, C.c_void_p)
    _bind(mixer, "klangpult_buffer_size", C.c_uint, C.c_void_p)
    _bind(mixer, "klangpult_xruns", C.c_ulonglong, C.c_void_p)
    _bind(mixer, "klangpult_reset_xruns", None, C.c_void_p)
    _bind(mixer, "klangpult_add_channel", C.c_int, C.c_void_p, C.c_uint, C.c_uint32, C.c_char_p, C.c_size_t)
    _bind(mixer, "klangpult_add_output", C.c_int, C.c_void_p, C.c_uint, C.c_uint32, C.c_char_p, C.c_size_t)
    _bind(mixer, "klangpult_remove_channel", C.c_int, C.c_void_p, C.c_uint, C.c_char_p, C.c_size_t)
    _bind(mixer, "klangpult_remove_output", C.c_int, C.c_void_p, C.c_uint, C.c_char_p, C.c_size_t)
    _bind(mixer, "klangpult_set_channel", None, C.c_void_p, C.c_uint, C.c_float, C.c_float,
          C.c_uint, C.c_uint)
    _bind(mixer, "klangpult_set_channel_eq", None, C.c_void_p, C.c_uint, C.POINTER(C.c_int))
    _bind(mixer, "klangpult_set_master", None, C.c_void_p, C.c_float, C.c_uint)
    _bind(mixer, "klangpult_set_output_routing", None, C.c_void_p, C.c_uint, C.c_float, C.c_uint,
          C.c_uint32, C.c_uint32)
    _bind(mixer, "klangpult_set_aux_send", None, C.c_void_p, C.c_uint, C.c_uint, C.c_float)
    _bind(mixer, "klangpult_set_output_send", None, C.c_void_p, C.c_uint, C.c_uint, C.c_float)
    _bind(mixer, "klangpult_fx_size", C.c_size_t)
    _bind(mixer, "klangpult_bind_fx", C.c_int, C.c_void_p, C.c_uint, C.c_uint, C.c_int)
    _bind(mixer, "klangpult_set_aux", None, C.c_void_p, C.c_uint, C.c_float, C.c_uint)
    _bind(mixer, "klangpult_set_aux_plan", None, C.c_void_p, C.c_uint64)
    peak_buffer = C.POINTER(C.c_float)
    _bind(mixer, "klangpult_meters", None, C.c_void_p, peak_buffer, peak_buffer, peak_buffer)
    _bind(mixer, "klangpult_pre_fader_meters", None, C.c_void_p, peak_buffer)
    _bind(mixer, "klangpult_aux_meters", None, C.c_void_p, peak_buffer)

    _bind(jack, "jack_get_client_name", C.c_char_p, C.c_void_p)
    _bind(jack, "jack_cpu_load", C.c_float, C.c_void_p)
    if hasattr(jack, "jack_get_version_string"):
        _bind(jack, "jack_get_version_string", C.c_char_p)
    _bind(jack, "jack_get_ports", NAME_VECTOR, C.c_void_p, C.c_char_p, C.c_char_p, C.c_ulong)
    _bind(jack, "jack_port_by_name", C.c_void_p, C.c_void_p, C.c_char_p)
    _bind(jack, "jack_port_flags", C.c_int, C.c_void_p)
    _bind(jack, "jack_port_type", C.c_char_p, C.c_void_p)
    _bind(jack, "jack_port_get_all_connections", NAME_VECTOR, C.c_void_p, C.c_void_p)
    _bind(jack, "jack_port_connected_to", C.c_int, C.c_void_p, C.c_char_p)
    _bind(jack, "jack_connect", C.c_int, C.c_void_p, C.c_char_p, C.c_char_p)
    _bind(jack, "jack_disconnect", C.c_int, C.c_void_p, C.c_char_p, C.c_char_p)
    _bind(jack, "jack_free", None, C.c_void_p)
    return mixer, jack


def _decode(name):
    return name.decode("utf-8", errors="surrogateescape")


def _encode(name):
    return name.encode("utf-8", errors="surrogateescape")


def _bounded(value, minimum, maximum, field):
    if not isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"{field} must be between {minimum} and {maximum}")
    return value


def _occupied(formats, index):
    return type(index) is int and 0 <= index < len(formats) and formats[index] is not None


def aux_order(routes):
    dependencies = {bus: set() for bus in range(AUX_COUNT)}
    for source, target in routes:
        if not all(type(port) is int and 0 <= port < AUX_PORT_COUNT for port in (source, target)):
            raise ValueError("Ungültiger Aux-Port.")
        dependencies[target // 2].add(source // 2)
    return tuple(TopologicalSorter(dependencies).static_order())


class AudioEngine:
    def __init__(self, client_name="Klangpult", *, initial_channels=True):
        self._lock = RLock()
        self._channel_formats = ["stereo"] * INITIAL_CHANNEL_COUNT if initial_channels else []
        self._output_formats = []
        self._next_channel_number = len(self._channel_formats) + 1
        self._next_output_number = 1
        self._mixer, self._jack = _load_libraries()
        version = getattr(self._jack, "jack_get_version_string", None)
        jack_version = (version() or b"") if version else b""
        self.is_pipewire = b"pipewire" in jack_version.lower()
        error = C.create_string_buffer(512)
        self._handle = self._mixer.klangpult_open(_encode(client_name), bool(initial_channels),
                                                error, len(error))
        if not self._handle:
            raise AudioError(_decode(error.value))
        self._client = self._mixer.klangpult_client(self._handle)
        name = self._jack.jack_get_client_name(self._client)
        self.client_name = _decode(name) if name else client_name

    def __enter__(self):
        return self

    def __exit__(self, *_exception):
        self.close()

    def close(self):
        with self._lock:
            if self._handle:
                self._mixer.klangpult_close(self._handle)
                self._handle = self._client = None

    @property
    def alive(self):
        with self._lock:
            return bool(self._handle and self._mixer.klangpult_alive(self._handle))

    @property
    def sample_rate(self):
        with self._lock:
            return self._mixer.klangpult_sample_rate(self._handle) if self._handle else 0

    @property
    def buffer_size(self):
        with self._lock:
            return self._mixer.klangpult_buffer_size(self._handle) if self._handle else 0

    @property
    def dsp_load(self):
        with self._lock:
            if self.alive:
                load = self._jack.jack_cpu_load(self._client)
                if isfinite(load) and load >= 0:
                    return load
            return None

    @property
    def xruns(self):
        with self._lock:
            return self._mixer.klangpult_xruns(self._handle) if self._handle else 0

    def reset_xruns(self):
        with self._lock:
            self._require_active()
            self._mixer.klangpult_reset_xruns(self._handle)

    def _require_active(self):
        if not self.alive:
            raise AudioError("The JACK connection has closed")

    def _add_strip(self, register, formats, format, number):
        self._require_active()
        if format not in ("mono", "stereo"):
            raise ValueError("Das Kanalformat muss Mono oder Stereo sein.")
        if type(number) is not int or not 1 <= number <= 0xFFFFFFFF:
            raise ValueError("Ungültige Kanalnummer.")
        error = C.create_string_buffer(512)
        index = register(self._handle, format == "mono", number, error, len(error))
        if index < 0:
            raise AudioError(_decode(error.value))
        if index == len(formats):
            formats.append(format)
        else:
            formats[index] = format
        return index

    def add_channel(self, format="stereo", number=None):
        with self._lock:
            number = self._next_channel_number if number is None else number
            index = self._add_strip(self._mixer.klangpult_add_channel, self._channel_formats,
                                    format, number)
            self._next_channel_number = max(self._next_channel_number, number + 1)
            return index

    def add_output(self, format="stereo", number=None):
        with self._lock:
            number = self._next_output_number if number is None else number
            index = self._add_strip(self._mixer.klangpult_add_output, self._output_formats,
                                    format, number)
            self._next_output_number = max(self._next_output_number, number + 1)
            return index

    def _remove_strip(self, unregister, formats, slot):
        with self._lock:
            self._require_active()
            if not _occupied(formats, slot):
                raise ValueError("Unbekannter JACK-Kanal.")
            error = C.create_string_buffer(512)
            if unregister(self._handle, slot, error, len(error)):
                raise AudioError(_decode(error.value))
            formats[slot] = None
            while formats and formats[-1] is None:
                formats.pop()

    def remove_channel(self, slot):
        self._remove_strip(self._mixer.klangpult_remove_channel, self._channel_formats, slot)

    def remove_output(self, slot):
        self._remove_strip(self._mixer.klangpult_remove_output, self._output_formats, slot)

    def set_channel(self, index, gain_db, pan, muted, solo):
        with self._lock:
            self._require_active()
            if not _occupied(self._channel_formats, index):
                raise ValueError("Invalid channel index")
            self._mixer.klangpult_set_channel(
                self._handle, index, _bounded(gain_db, -60, 6, "Gain"),
                _bounded(pan, -1, 1, "Pan"), bool(muted), bool(solo),
            )

    def set_channel_eq(self, index, eq):
        values = EQ_VECTOR(*(round(eq[key] * 10) if key.endswith(("Db", "Q")) else eq[key]
                             for key in EQ_RULES))
        with self._lock:
            self._require_active()
            if not _occupied(self._channel_formats, index):
                raise ValueError("Ungültiger Eingangskanal.")
            self._mixer.klangpult_set_channel_eq(self._handle, index, values)

    def set_master(self, gain_db, muted=False):
        with self._lock:
            self._require_active()
            self._mixer.klangpult_set_master(
                self._handle, _bounded(gain_db, -60, 6, "Gain"), bool(muted),
            )

    def set_output(self, index, gain_db, muted=False, inputs=(), *, pre_inputs=()):
        with self._lock:
            self._require_active()
            if not _occupied(self._output_formats, index):
                raise ValueError("Ungültiger Ausgangskanal.")
            input_mask = 0
            for strip in inputs:
                if not _occupied(self._channel_formats, strip):
                    raise ValueError("Ungültiger Eingangskanal.")
                input_mask |= 1 << strip
            pre_mask = 0
            for strip in pre_inputs:
                if not _occupied(self._channel_formats, strip) or not (input_mask & (1 << strip)):
                    raise ValueError("Die Pre-Fader-Quelle muss dem Ausgang zugewiesen sein.")
                pre_mask |= 1 << strip
            self._mixer.klangpult_set_output_routing(
                self._handle, index, _bounded(gain_db, -60, 6, "Gain"), bool(muted), input_mask, pre_mask,
            )

    def set_aux_sends(self, index, levels, *, output=False):
        if len(levels) != AUX_COUNT:
            raise ValueError("Erwartet werden drei Aux-Pegel.")
        values = [_bounded(gain, -60, 6, "Aux-Pegel") for gain in levels]
        with self._lock:
            self._require_active()
            if output:
                # MAX_OUTPUTS follows the assignable outputs and selects the master.
                if index != MAX_OUTPUTS and not _occupied(self._output_formats, index):
                    raise ValueError("Unbekannter Ausgangskanal.")
                change = self._mixer.klangpult_set_output_send
            else:
                if not _occupied(self._channel_formats, index):
                    raise ValueError("Unbekannter Eingangskanal.")
                change = self._mixer.klangpult_set_aux_send
            for bus, gain in enumerate(values):
                change(self._handle, index, bus, gain)

    @property
    def fx_size(self):
        return self._mixer.klangpult_fx_size()

    def bind_fx(self, target, fd=-1):
        with self._lock:
            self._require_active()
            if self._mixer.klangpult_bind_fx(self._handle, *target, fd):
                raise AudioError("Die Effektkette konnte nicht mit dem Kanal verbunden werden.")

    def set_aux(self, bus, gain_db, muted=False):
        with self._lock:
            self._require_active()
            if not 0 <= bus < AUX_COUNT:
                raise ValueError("Unbekannter Aux-Weg.")
            self._mixer.klangpult_set_aux(self._handle, bus, _bounded(gain_db, -60, 6, "Gain"), bool(muted))

    def set_aux_routes(self, routes):
        routes = tuple(routes)
        ordered = aux_order(routes)
        plan = 0
        for source, target in routes:
            plan |= 1 << (source * AUX_PORT_COUNT + target)
        for step, bus in enumerate(ordered):
            plan |= bus << (AUX_PORT_COUNT ** 2 + 2 * step)
        with self._lock:
            self._require_active()
            self._mixer.klangpult_set_aux_plan(self._handle, plan)

    def meters(self):
        with self._lock:
            channel_buffer = C.c_float * (2 * len(self._channel_formats))
            channels = channel_buffer()
            pre_fader = channel_buffer()
            master = (C.c_float * 2)()
            outputs = (C.c_float * (2 * len(self._output_formats)))()
            aux = (C.c_float * AUX_PORT_COUNT)()
            if self.alive:
                self._mixer.klangpult_meters(self._handle, channels, master, outputs)
                self._mixer.klangpult_pre_fader_meters(self._handle, pre_fader)
                self._mixer.klangpult_aux_meters(self._handle, aux)
            channel_peaks = []
            pre_fader_peaks = []
            for index, format in enumerate(self._channel_formats):
                if format is None:
                    channel_peaks.append(None)
                    pre_fader_peaks.append(None)
                    continue
                post = channels[2 * index:2 * index + 2]
                pre = pre_fader[2 * index:2 * index + 2]
                channel_peaks.append([max(post)] if format == "mono" else post)
                pre_fader_peaks.append([max(pre)] if format == "mono" else pre)
            output_peaks = []
            for index, format in enumerate(self._output_formats):
                sides = 1 if format == "mono" else 2
                output_peaks.append(outputs[2 * index:2 * index + sides] if format is not None else None)
            return {
                "channels": channel_peaks, "pre_channels": pre_fader_peaks,
                "master": list(master), "outputs": output_peaks,
                "auxes": [aux[index:index + 2] for index in range(0, AUX_PORT_COUNT, 2)],
            }

    def _names(self, names):
        if not names:
            return []
        try:
            result = []
            for name in names:
                if name is None:
                    break
                result.append(name)
            return result
        finally:
            self._jack.jack_free(names)

    def _ports(self, direction):
        names = self._names(self._jack.jack_get_ports(self._client, None, AUDIO_TYPE, direction))
        ports = []
        for name in names:
            handle = self._jack.jack_port_by_name(self._client, name)
            if not handle:
                continue
            flags = self._jack.jack_port_flags(handle)
            full_name = _decode(name)
            group, _, short_name = full_name.partition(":")
            ports.append({
                "id": full_name,
                "name": short_name,
                "group": group,
                "own": group == self.client_name,
                "physical": bool(flags & IS_PHYSICAL),
            })
        return ports

    def graph(self):
        with self._lock:
            self._require_active()
            sources = self._ports(IS_OUTPUT)
            destinations = self._ports(IS_INPUT)
            destination_ids = {port["id"] for port in destinations}
            connections = []
            for source in sources:
                handle = self._jack.jack_port_by_name(self._client, _encode(source["id"]))
                if not handle:
                    continue
                names = self._names(self._jack.jack_port_get_all_connections(self._client, handle))
                for name in names:
                    destination = _decode(name)
                    if destination in destination_ids:
                        connections.append([source["id"], destination])
            return {"sources": sources, "destinations": destinations, "connections": connections}

    def _patch(self, source, destination, *, connect):
        if not source or not destination or "\0" in source or "\0" in destination:
            raise AudioError("Invalid JACK port name")
        origin, target = _encode(source), _encode(destination)
        with self._lock:
            self._require_active()
            output = self._jack.jack_port_by_name(self._client, origin)
            input_port = self._jack.jack_port_by_name(self._client, target)
            if not output or not input_port:
                raise AudioError("The JACK port is no longer available")
            if not (self._jack.jack_port_flags(output) & IS_OUTPUT and
                    self._jack.jack_port_flags(input_port) & IS_INPUT and
                    self._jack.jack_port_type(output) == self._jack.jack_port_type(input_port) == AUDIO_TYPE):
                raise AudioError("Select a JACK audio output and a JACK audio input")
            if connect:
                status = self._jack.jack_connect(self._client, origin, target)
                if status in (0, errno.EEXIST):
                    return
                raise AudioError(f"JACK could not connect {source} to {destination} ({status})")
            if not self._jack.jack_port_connected_to(output, target):
                return
            status = self._jack.jack_disconnect(self._client, origin, target)
            if status != 0:
                raise AudioError(f"JACK could not disconnect {source} from {destination} ({status})")

    def connect(self, source, destination):
        self._patch(source, destination, connect=True)

    def disconnect(self, source, destination):
        self._patch(source, destination, connect=False)
