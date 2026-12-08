"""Read the JACK clock and control its verified PipeWire graph when available."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from threading import RLock
from time import monotonic, sleep

STANDARD_RATES = (44100, 48000, 88200, 96000, 176400, 192000)
CACHE_SECONDS = 3.0
COMMAND_TIMEOUT = 1.0
RATE_SETTLE_SECONDS = 0.8
HARDWARE_RATE = re.compile(r"^rate:\s*(\d+)\b", re.MULTILINE)


class SampleRateError(RuntimeError):
    """The audio graph does not expose a verified sample-rate change."""


def _int(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    return None


def _props(record):
    return record.get("info", {}).get("props", {})


def _alsa_rates(card_number):
    rates = {"c": set(), "p": set()}
    card = Path("/proc/asound") / f"card{card_number}"
    for params in card.glob("pcm*[cp]/sub*/hw_params"):
        try:
            rate = HARDWARE_RATE.search(params.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if rate:
            direction = params.parent.parent.name[-1]
            rates[direction].add(int(rate.group(1)))
    return rates


def _usb_devices(records):
    nodes = {}
    devices = []
    for record in records:
        props = _props(record)
        if record.get("type") == "PipeWire:Interface:Node":
            device_id = _int(props.get("device.id"))
            card_number = _int(props.get("api.alsa.pcm.card"))
            if device_id is not None and card_number is not None:
                nodes.setdefault(device_id, set()).add(card_number)
        elif record.get("type") == "PipeWire:Interface:Device" and props.get("device.api") == "alsa":
            if props.get("device.bus") == "usb" or str(props.get("device.name", "")).startswith("alsa_card.usb-"):
                devices.append((record, props))

    report = []
    for record, props in devices:
        cards = nodes.get(_int(record.get("id")), set()).copy()
        card = _int(props.get("api.alsa.card"))
        if card is not None:
            cards.add(card)
        rates = {"c": set(), "p": set()}
        for card in cards:
            for direction, values in _alsa_rates(card).items():
                rates[direction].update(values)
        name = (props.get("device.description") or props.get("device.nick") or
                props.get("api.alsa.card.name") or props.get("device.name") or "USB-Audiointerface")
        device = {"name": str(name)}
        for direction, key in (("c", "captureRate"), ("p", "playbackRate")):
            if len(rates[direction]) == 1:
                device[key] = next(iter(rates[direction]))
        report.append(device)
    return sorted(report, key=lambda device: device["name"].casefold())


class SampleRateControl:
    def __init__(self, engine):
        self.engine = engine
        self._lock = RLock()
        # The CLI inherits the same runtime directory and remote selectors as the JACK client.
        self._environment = os.environ.copy()
        self._metadata = shutil.which("pw-metadata", path=self._environment.get("PATH"))
        self._dump = shutil.which("pw-dump", path=self._environment.get("PATH"))
        self._cached_at = 0.0
        self._cached = None

    def _run(self, executable, *arguments):
        try:
            return subprocess.run(
                [executable, *arguments], capture_output=True, check=True, timeout=COMMAND_TIMEOUT,
                env=self._environment, encoding="utf-8", errors="replace",
            ).stdout
        except (OSError, subprocess.SubprocessError) as error:
            raise SampleRateError("PipeWire antwortet nicht auf die Abtastratenabfrage.") from error

    def _read_graph(self):
        if not self._dump:
            raise SampleRateError("Das PipeWire-Werkzeug pw-dump fehlt.")
        try:
            records = json.loads(self._run(self._dump))
        except ValueError as error:
            raise SampleRateError("Der PipeWire-Audiograph konnte nicht gelesen werden.") from error
        if not isinstance(records, list):
            raise SampleRateError("Der PipeWire-Audiograph konnte nicht gelesen werden.")

        clients = {_int(record.get("id")) for record in records
                   if record.get("type") == "PipeWire:Interface:Client" and
                   _props(record).get("client.api") == "jack" and
                   _int(_props(record).get("pipewire.sec.pid", _props(record).get("application.process.id"))) == os.getpid()}
        if not any(record.get("type") == "PipeWire:Interface:Node" and
                   _int(_props(record).get("client.id")) in clients and
                   _props(record).get("node.name") == self.engine.client_name for record in records):
            raise SampleRateError("Der JACK-Client von TASCAM RackMixer wurde in diesem PipeWire-Audiographen nicht gefunden.")

        for record in records:
            if (record.get("type") == "PipeWire:Interface:Metadata" and
                    record.get("props", {}).get("metadata.name") == "settings"):
                for entry in record.get("metadata", []):
                    if _int(entry.get("subject")) == 0 and entry.get("key") == "clock.force-rate":
                        forced_rate = _int(entry.get("value"))
                        if forced_rate is not None and forced_rate >= 0:
                            return records, forced_rate, "w" in record.get("permissions", ())
        raise SampleRateError("PipeWire stellt die Takteinstellung clock.force-rate nicht bereit.")

    def status(self, refresh=False):
        with self._lock:
            if not self.engine.is_pipewire:
                return {
                    "mode": "jack", "sampleRate": self.engine.sample_rate, "forcedRate": None,
                    "rates": [], "canChange": False, "devices": [],
                    "message": "Bei klassischem JACK wird die Abtastrate am JACK-Server eingestellt.",
                }
            now = monotonic()
            if refresh or self._cached is None or now - self._cached_at >= CACHE_SECONDS:
                self._cached = self._pipewire_status()
                self._cached_at = monotonic()
            return {**self._cached, "sampleRate": self.engine.sample_rate}

    def _pipewire_status(self):
        status = {"mode": "pipewire", "forcedRate": None, "rates": list(STANDARD_RATES),
                  "canChange": False, "devices": []}
        try:
            records, forced_rate, writable = self._read_graph()
            status.update(forcedRate=forced_rate, devices=_usb_devices(records))
            if not self._metadata:
                status["message"] = "Das PipeWire-Werkzeug pw-metadata fehlt."
            elif not writable:
                status["message"] = "Die PipeWire-Takteinstellung ist schreibgeschützt."
            else:
                status["canChange"] = True
        except SampleRateError as error:
            status["message"] = str(error)
        return status

    def set_rate(self, rate):
        if type(rate) is not int or (rate != 0 and rate not in STANDARD_RATES):
            raise SampleRateError("Diese Abtastrate steht nicht zur Auswahl.")
        with self._lock:
            if not self.engine.is_pipewire:
                raise SampleRateError("Bei klassischem JACK wird die Abtastrate am JACK-Server eingestellt.")
            if not self._metadata:
                raise SampleRateError("Das PipeWire-Werkzeug pw-metadata fehlt.")
            _, previous_force, writable = self._read_graph()
            if not writable:
                raise SampleRateError("Die PipeWire-Takteinstellung ist schreibgeschützt.")
            if not self.engine.alive:
                raise SampleRateError("Die JACK-Verbindung wurde getrennt.")

            previous_rate = self.engine.sample_rate
            if previous_force != rate:
                self._cached = None
                self._run(self._metadata, "-n", "settings", "0", "clock.force-rate", str(rate))
                _, confirmed, _ = self._read_graph()
                if confirmed != rate:
                    raise SampleRateError("PipeWire hat die gewählte Abtastrate nicht bestätigt.")

            deadline = monotonic() + RATE_SETTLE_SECONDS
            while rate and self.engine.alive and self.engine.sample_rate != rate and monotonic() < deadline:
                sleep(0.025)
            if not rate and previous_force and previous_rate == previous_force:
                # After releasing the force, PipeWire may keep the current rate by design.
                deadline = monotonic() + 0.2
                while self.engine.alive and self.engine.sample_rate == previous_rate and monotonic() < deadline:
                    sleep(0.025)
            current_rate = self.engine.sample_rate
            pending = bool(rate and current_rate != rate)
            result = {"sampleRate": current_rate, "forcedRate": rate, "pending": pending}
            if pending:
                result["message"] = "PipeWire hat die Vorgabe übernommen. Der Audiotakt wird noch gemeldet."
            self._cached = None
            return result
