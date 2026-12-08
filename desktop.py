#!/usr/bin/env python3
"""Run TASCAM RackMixer in a GTK window with an embedded, local-only WebView."""

import argparse
from contextlib import suppress
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import threading

from app import APP_NAME, ROOT, ControlHandler, Mixer
from native.audio import AudioError


APP_ID = "de.klangpult.Klangpult"
PIPEWIRE_RETRY = "KLANGPULT_TRIED_PW_JACK"
WINDOWS = {
    "main": (APP_NAME, 1010, 620),
    "mixer": (f"{APP_NAME} · Mischpult", 920, 478),
    "patchbay": (f"{APP_NAME} · Patchbay", 920, 365),
}


class DesktopControlHandler(ControlHandler):
    timeout = 5


class DesktopServer(ThreadingHTTPServer):
    # Let any in-flight controls finish before closing the audio engine.
    daemon_threads = False


def retry_with_pipewire(mixer, arguments, demo):
    if demo or mixer.engine or os.environ.get(PIPEWIRE_RETRY):
        return
    wrapper = shutil.which("pw-jack")
    if not wrapper:
        return
    remote = Path(os.environ.get("PIPEWIRE_REMOTE") or "pipewire-0")
    if not remote.is_absolute():
        runtime = next((os.environ.get(name) for name in
                        ("PIPEWIRE_RUNTIME_DIR", "XDG_RUNTIME_DIR", "USERPROFILE")
                        if os.environ.get(name)), None)
        if runtime is None:
            return
        remote = Path(runtime) / remote
    if not remote.is_socket():
        return

    mixer.close()
    environment = {**os.environ, PIPEWIRE_RETRY: "1"}
    command = [wrapper, sys.executable, str(Path(__file__).resolve()), *arguments]
    try:
        os.execve(wrapper, command, environment)
    except OSError as error:
        print(f"{APP_NAME} konnte pw-jack nicht starten: {error}", file=sys.stderr)


class WindowWorkspace:
    def __init__(self, application, uri, mixer, Gtk, Gdk, WebKit2):
        self.application = application
        self.uri = uri
        self.mixer = mixer
        self.Gtk = Gtk
        self.Gdk = Gdk
        self.WebKit2 = WebKit2
        self.context = WebKit2.WebContext.new_ephemeral()
        self.windows = {}
        self.geometry = {}
        self.display = Gdk.Display.get_default()
        self.x11 = self.display.__gtype__.name == "GdkX11Display"

    def present(self, view):
        existing = self.windows.get(view)
        if existing:
            existing[0].present()
            return

        title, width, height = WINDOWS[view]
        window = self.Gtk.ApplicationWindow(application=self.application, title=title)
        window.set_icon_name("klangpult")
        window.set_size_request(300, 225)
        saved = self.geometry.get(view)
        if saved:
            width, height, position = saved
            if position and self.position_visible(*position):
                window.move(*position)
        window.set_default_size(width, height)

        content = self.WebKit2.UserContentManager()
        content.register_script_message_handler("klangpultWindow")
        content.connect("script-message-received::klangpultWindow", self.on_message, view)
        web_view = self.WebKit2.WebView(web_context=self.context, user_content_manager=content)
        background = self.Gdk.RGBA()
        background.parse("#111215")
        web_view.set_background_color(background)
        web_view.connect("decide-policy", self.decide_policy)

        self.windows[view] = (window, web_view)
        window.connect("configure-event", self.remember_geometry, view)
        window.connect("destroy", self.on_destroy, view)
        window.add(web_view)
        web_view.load_uri(self.uri if view == "main" else f"{self.uri}?view={view}")
        window.show_all()
        window.present()

    def position_visible(self, x, y):
        monitor = self.display.get_monitor_at_point(x, y)
        if monitor is None:
            return False
        bounds = monitor.get_workarea()
        return bounds.x <= x < bounds.x + bounds.width and bounds.y <= y < bounds.y + bounds.height

    def remember_geometry(self, window, event, view):
        state = window.get_window().get_state()
        if not state & (self.Gdk.WindowState.MAXIMIZED | self.Gdk.WindowState.FULLSCREEN):
            position = tuple(window.get_position()) if self.x11 else None
            self.geometry[view] = (event.width, event.height, position)
        return False

    def on_destroy(self, _window, view):
        self.windows.pop(view, None)
        if view != "main":
            self.publish()

    def publish(self):
        main = self.windows.get("main")
        if main:
            detached = json.dumps([view for view in self.windows if view != "main"])
            script = f"document.dispatchEvent(new CustomEvent('klangpult-window-state', {{detail: {detached}}}));"
            main[1].evaluate_javascript(script, -1, None, None, None, None, None)

    def window_error(self, view, text):
        window = self.windows.get(view)
        if window:
            detail = json.dumps(text)
            script = f"document.dispatchEvent(new CustomEvent('klangpult-window-error', {{detail: {detail}}}));"
            window[1].evaluate_javascript(script, -1, None, None, None, None, None)

    def open_patchichi(self, view):
        from gi.repository import Gio, GLib

        bundled = ROOT / "patchichi" / "src" / "patchichi.py"
        if bundled.is_file():
            command = [sys.executable, str(bundled)]
        elif executable := shutil.which("patchichi"):
            command = [executable]
        else:
            self.window_error(view, "Zum Öffnen der alternativen Patchbay wird Patchichi benötigt. "
                                    "Das Ubuntu-Studio-Paket bringt es mit.")
            return

        snapshot = None
        try:
            scene = self.mixer.patchichi_export()
            data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
            directory = data_home / "klangpult" / "patchichi"
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=directory, prefix="RackMixer-", suffix=".patchichi.json",
                                             delete=False) as file:
                snapshot = Path(file.name)
                file.write(scene)
            process = Gio.Subprocess.new([*command, str(snapshot)], Gio.SubprocessFlags.NONE)
        except (AudioError, OSError, GLib.Error) as error:
            if snapshot is not None:
                with suppress(OSError):
                    snapshot.unlink(missing_ok=True)
            print(f"{APP_NAME}: {error}", file=sys.stderr)
            self.window_error(view, "Patchichi konnte nicht geöffnet werden.")
            return

        def finished(child, result, *_):
            try:
                child.wait_check_finish(result)
            except GLib.Error as error:
                print(f"{APP_NAME}: {error}", file=sys.stderr)
                self.window_error(view, "Patchichi wurde mit einem Fehler beendet.")

        process.wait_check_async(None, finished)

    def on_message(self, _content, result, source):
        try:
            message = json.loads(result.get_js_value().to_string())
        except (ValueError, TypeError):
            return
        if not isinstance(message, dict):
            return
        command = message.get("command")
        panel = message.get("panel")
        if source == "main" and command == "status":
            self.publish()
        elif panel == "patchbay" and source in ("main", "patchbay") and command == "open-patchichi":
            self.open_patchichi(source)
        elif panel in ("mixer", "patchbay"):
            if source == "main" and command == "open":
                self.present(panel)
                self.publish()
            elif command == "dock" and source in ("main", panel):
                self.present("main")
                window = self.windows.get(panel)
                if window:
                    window[0].close()

    def decide_policy(self, _web_view, decision, decision_type):
        if decision_type == self.WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
            target = decision.get_navigation_action().get_request().get_uri()
            if target and target.startswith(self.uri):
                return False
        elif decision_type != self.WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            return False
        decision.ignore()
        return True


def run_desktop(args, arguments, Gtk, Gdk, Gio, GLib, WebKit2):
    # Try provider fallback before GTK can acquire its application D-Bus name.
    mixer = Mixer(args.demo, args.session)
    retry_with_pipewire(mixer, arguments, args.demo)
    app_id = f"{APP_ID}.Demo" if args.demo else APP_ID
    application = Gtk.Application(application_id=app_id, flags=Gio.ApplicationFlags.FLAGS_NONE)
    server = None
    server_thread = None
    workspace = None
    failed = False

    def activate(app):
        nonlocal server, server_thread, workspace, failed
        try:
            if workspace is None:
                server = DesktopServer(("127.0.0.1", 0), DesktopControlHandler)
                server.mixer = mixer
                server.local_only = True
                server_thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1},
                                                 name="Klangpult-Steuerung", daemon=True)
                server_thread.start()
                uri = f"http://127.0.0.1:{server.server_port}/"
                workspace = WindowWorkspace(app, uri, mixer, Gtk, Gdk, WebKit2)
            workspace.present("main")
        except (OSError, RuntimeError, GLib.Error) as error:
            failed = True
            print(f"{APP_NAME} konnte nicht gestartet werden: {error}", file=sys.stderr)
            dialog = Gtk.MessageDialog(message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.CLOSE,
                                       text=f"{APP_NAME} konnte nicht gestartet werden.")
            dialog.format_secondary_text(str(error))
            app.add_window(dialog)
            dialog.connect("response", lambda widget, _response: widget.destroy())
            dialog.show_all()

    def quit_app():
        application.quit()
        return GLib.SOURCE_CONTINUE

    application.connect("activate", activate)
    sources = [GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signum, quit_app)
               for signum in (signal.SIGINT, signal.SIGTERM)]
    try:
        result = application.run(["klangpult"])
        return 1 if failed else result
    finally:
        for source in sources:
            GLib.source_remove(source)
        if server is not None:
            if server_thread is not None and server_thread.is_alive():
                server.shutdown()
                server_thread.join()
            server.server_close()
        mixer.close()


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(prog="klangpult", description=f"{APP_NAME} als Linux-Desktop-Anwendung öffnen.")
    parser.add_argument("--demo", action="store_true", help="Pegel und Patchbay ohne Audio-Server simulieren.")
    parser.add_argument("--session", type=Path, help="Eigene Sitzungsdatei verwenden.")
    args = parser.parse_args(arguments)
    try:
        import gi
        gi.require_version("Gdk", "3.0")
        gi.require_version("Gtk", "3.0")
        gi.require_version("WebKit2", "4.1")
        from gi.repository import Gdk, Gio, GLib, Gtk, WebKit2
    except (ImportError, ValueError) as error:
        parser.exit(1, f"{APP_NAME} benötigt GTK 3 und WebKitGTK 4.1 für Python 3: {error}\n")
    GLib.set_prgname("klangpult")
    GLib.set_application_name(APP_NAME)
    Gdk.set_program_class("klangpult")
    if not Gtk.init_check()[0]:
        parser.exit(1, f"{APP_NAME} benötigt eine laufende grafische Linux-Sitzung.\n")
    return run_desktop(args, arguments, Gtk, Gdk, Gio, GLib, WebKit2)


if __name__ == "__main__":
    sys.exit(main())
