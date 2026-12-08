"""Find native VST effects and supervise the Carla process for a mixer strip."""

import hashlib
import mmap
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
from uuid import uuid4

from native.audio import AudioError


MAX_EFFECTS = 8
CARLA_IS_SYNTH = 0x04
WORKER = Path(__file__).with_name("fx-worker")
VST3_ADAPTER = Path(__file__).with_name("vst3-bundle.so")
CARLA_LIB = Path(os.environ.get("KLANGPULT_CARLA_LIB", "/usr/lib/carla"))
SCANNER = CARLA_LIB / "carla-discovery-native"
WORD = struct.Struct("=I")
DEMO_PLUGINS = {
    key: {"pluginId": key, "name": name, "format": fmt, "path": "", "label": "", "uniqueId": 0}
    for key, name, fmt in (
        ("demo-eq", "Demo Equalizer", "vst3"),
        ("demo-compressor", "Demo Kompressor", "vst3"),
        ("demo-delay", "Demo Delay", "vst2"),
    )
}


def public_plugin(plugin):
    return {key: plugin[key] for key in ("pluginId", "name", "format")}


def load_racks(records, strip_ids):
    racks = {}
    if not isinstance(records, dict):
        return racks
    for target, rack in records.items():
        if target not in strip_ids or not isinstance(rack, dict):
            continue
        plugins = rack.get("plugins")
        if not isinstance(plugins, list) or not 1 <= len(plugins) <= MAX_EFFECTS:
            continue
        if not all(
            isinstance(plugin, dict)
            and all(isinstance(plugin.get(key), str) and "\0" not in plugin[key]
                    for key in ("id", "pluginId", "name", "path", "label"))
            and re.fullmatch(r"[a-f0-9]{32}", plugin["id"])
            and plugin.get("format") in ("vst2", "vst3")
            and type(plugin.get("uniqueId")) is int
            and -(2**63) <= plugin["uniqueId"] < 2**63
            for plugin in plugins
        ):
            continue
        racks[target] = {"plugins": plugins, "bypass": rack.get("bypass") is True}
    return racks


def plugin_files(fmt):
    suffix = ".so" if fmt == "vst2" else ".vst3"
    directory = "vst" if fmt == "vst2" else "vst3"
    variable = "VST_PATH" if fmt == "vst2" else "VST3_PATH"
    folders = [Path.home() / f".{directory}", Path("/usr/lib") / directory,
               Path("/usr/local/lib") / directory]
    folders += [Path(path).expanduser() for path in os.environ.get(variable, "").split(os.pathsep) if path]
    seen = set()
    for folder in folders:
        for location, dirs, files in os.walk(folder):
            for name in sorted(dirs + files):
                if not name.endswith(suffix):
                    continue
                if name in dirs:
                    dirs.remove(name)
                path = Path(location) / name
                # VST2 symlinks may select different effects from the same binary.
                if str(path) not in seen:
                    seen.add(str(path))
                    yield str(path)


def scan_file(fmt, path):
    env = {**os.environ, "CARLA_DISCOVERY_NO_PROCESSING_CHECKS": "1"}
    try:
        scan = subprocess.run(
            [str(SCANNER), "vst" if fmt == "vst2" else fmt, path],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=45, text=True, errors="replace", check=False,
        )
        output = scan.stdout
    except subprocess.TimeoutExpired as error:
        output = (error.stdout or b"").decode(errors="replace")
    except OSError:
        return
    record = {}
    multi_class = fmt == "vst3" and output.count("carla-discovery::init::") > 1
    for line in output.splitlines():
        if not line.startswith("carla-discovery::"):
            continue
        field, _, value = line.removeprefix("carla-discovery::").partition("::")
        if field == "init":
            record = {}
        elif field == "end":
            try:
                if int(record["hints"]) & CARLA_IS_SYNTH or any(
                    int(record[port]) not in (1, 2) for port in ("audio.ins", "audio.outs")
                ):
                    continue
                name, label = record["name"], record["label"]
                unique_id = int(record["uniqueId"])
                key = hashlib.sha256(f"{fmt}\0{path}\0{label}\0{unique_id}".encode()).hexdigest()
                yield {"pluginId": key, "name": name, "format": fmt, "path": path,
                       "label": label, "uniqueId": unique_id, "multiClass": multi_class}
            except (KeyError, ValueError):
                continue
        else:
            record[field] = value


class EffectCatalog:
    def __init__(self):
        self.lock = threading.Lock()
        self.plugins = {}
        self.scanning = False
        self.scanned = False

    def scan(self):
        found = {}
        try:
            for fmt in ("vst3", "vst2"):
                for path in plugin_files(fmt):
                    for plugin in scan_file(fmt, path):
                        found[plugin["pluginId"]] = plugin
                    with self.lock:
                        self.plugins = found.copy()
        finally:
            with self.lock:
                self.scanning = False
                self.scanned = True

    def state(self, demo, refresh):
        if demo:
            return {"mode": "demo", "scanning": False,
                    "plugins": [public_plugin(item) for item in DEMO_PLUGINS.values()]}
        if not WORKER.is_file() or not SCANNER.is_file():
            return {"mode": "unavailable", "scanning": False, "plugins": []}
        with self.lock:
            if (refresh or not self.scanned) and not self.scanning:
                self.scanning = True
                threading.Thread(target=self.scan, daemon=True).start()
            plugins = sorted(self.plugins.values(), key=lambda item: (item["name"].casefold(), item["format"]))
            return {"mode": "live", "scanning": self.scanning, "plugins": [public_plugin(item) for item in plugins]}

    def plugin(self, key, demo):
        with self.lock:
            plugin = (DEMO_PLUGINS if demo else self.plugins).get(key)
        return {**plugin, "id": uuid4().hex} if plugin else None


class EffectRack:
    # Field offsets in FxShared. Its total size comes from the same C header.
    STATUS, EDITOR, SAVE, SAVED = (0, 4, 8, 12)
    ERROR = slice(16, 272)

    def __init__(self, engine, plugins, state_dir):
        if not WORKER.is_file():
            raise AudioError("Der Carla-Plugin-Host fehlt.")
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.fd = os.memfd_create("klangpult-fx")
        self.memory = None
        self.process = None
        self.bundles = None
        command = [str(WORKER), str(self.fd), str(engine.sample_rate), str(engine.buffer_size)]
        try:
            for plugin in plugins:
                path = self.wrap_bundle(plugin) if plugin.get("multiClass") is True else plugin["path"]
                command.extend([plugin["format"], path, plugin["label"], str(plugin["uniqueId"]),
                                str(state_dir / f'{plugin["id"]}.carxs')])
            os.ftruncate(self.fd, engine.fx_size)
            self.memory = mmap.mmap(self.fd, engine.fx_size)
            self.process = subprocess.Popen(
                command, pass_fds=(self.fd,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            until = time.monotonic() + 8
            while self.process.poll() is None and time.monotonic() < until:
                status, = WORD.unpack_from(self.memory, self.STATUS)
                if status == 1:
                    return
                if status == 2:
                    break
                time.sleep(0.01)
            error = self.memory[self.ERROR].split(b"\0", 1)[0].decode(errors="replace")
            raise AudioError(error or "Der Plugin-Prozess konnte die Effektkette nicht starten.")
        except Exception:
            self.close()
            raise

    @property
    def alive(self):
        return self.process.poll() is None

    def wrap_bundle(self, plugin):
        if not VST3_ADAPTER.is_file():
            raise AudioError("Die Unterstützung für VST3-Bundles fehlt.")
        if self.bundles is None:
            self.bundles = tempfile.TemporaryDirectory(prefix="klangpult-vst3-")
        original = Path(plugin["path"]).absolute()
        bundle = Path(self.bundles.name) / f'{plugin["id"]}.vst3'
        arch = f"{os.uname().machine}-linux"
        binary_dir = bundle / "Contents" / arch
        binary_dir.mkdir(parents=True)
        binary = binary_dir / f"{bundle.stem}.so"
        original_binary = original / "Contents" / arch / f"{original.stem}.so" if original.is_dir() else original
        if not original_binary.is_file():
            raise AudioError(f'Die Plugin-Datei für {plugin["name"]} fehlt.')
        resources = original / "Contents" / "Resources"
        if resources.is_dir():
            (bundle / "Contents" / "Resources").symlink_to(resources)
        shutil.copyfile(VST3_ADAPTER, binary)
        binary.with_suffix(".so.target").write_text(f'{original_binary}\n{plugin["label"]}\n', encoding="utf-8")
        return str(bundle)

    def editor(self, index):
        WORD.pack_into(self.memory, self.EDITOR, index + 1)

    def save(self):
        if not self.alive:
            return
        WORD.pack_into(self.memory, self.SAVED, 0)
        WORD.pack_into(self.memory, self.SAVE, 1)
        until = time.monotonic() + 1
        while self.alive and time.monotonic() < until:
            if WORD.unpack_from(self.memory, self.SAVED)[0]:
                return
            time.sleep(0.01)

    def close(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.memory is not None:
            self.memory.close()
        os.close(self.fd)
        if self.bundles is not None:
            self.bundles.cleanup()
