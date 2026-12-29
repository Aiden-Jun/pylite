"""The local web server behind PyLite. Only this computer can reach it."""
import argparse
import json
import os
import queue
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import webbrowser
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import errors
from .terminal import Terminal

STATIC = Path(__file__).parent / "static"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".png": "image/png"}
HIDDEN = {"__pycache__", "node_modules", "venv", "env"}
MAX_FILE = 2_000_000
MAX_BODY = 8_000_000
DEFAULTS = {"theme": "dark", "fontSize": 15}
STARTER = '''# Welcome to PyLite! Press Run to start this program.

name = input("What's your name? ")
print("Hello, " + name + "!")

for number in range(1, 4):
    print(number, "x 2 =", number * 2)
'''


class Problem(Exception):
    """Something went wrong that the person using PyLite should read about."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Workspace:
    """The open folder. Every file PyLite touches has to be inside it."""

    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        if not self.root.is_dir():
            raise Problem(f"{self.root} isn't a folder.")

    def resolve(self, relative):
        path = (self.root / relative).resolve()
        if path != self.root and self.root not in path.parents:
            raise Problem("That file is outside the open folder.", 403)
        return path

    def item(self, relative):
        """Like resolve, but for renaming and deleting: never the folder itself."""
        if not relative or Path(relative).name in ("", ".", ".."):
            raise Problem("Choose a file first.")
        parent = self.resolve(str(Path(relative).parent))
        return parent / Path(relative).name

    def list(self, relative):
        entries = []
        for entry in self.resolve(relative).iterdir():
            if entry.name.startswith(".") or entry.name in HIDDEN:
                continue
            entries.append({"name": entry.name, "dir": entry.is_dir(),
                            "path": entry.relative_to(self.root).as_posix()
                            if not relative else f"{relative}/{entry.name}"})
        return sorted(entries, key=lambda e: (not e["dir"], e["name"].lower()))

    def read(self, relative):
        path = self.resolve(relative)
        if not path.is_file():
            raise Problem(f"{path.name} doesn't exist any more.", 404)
        if path.stat().st_size > MAX_FILE:
            raise Problem(f"{path.name} is too big to open here.")
        data = path.read_bytes()
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = None
        if text is None or "\0" in text:
            raise Problem(f"{path.name} isn't a text file, so it can't be edited here.")
        return {"path": relative, "text": text.replace("\r\n", "\n"),
                "version": version(path), "crlf": "\r\n" in text}

    def write(self, relative, text, expected, crlf=False):
        """Save, unless the file changed since it was opened. Never leaves half a file."""
        path = self.resolve(relative)
        if expected is not None and version(path) != expected:
            raise Problem(f"{path.name} was changed by another program.", 409)
        if crlf:
            text = text.replace("\n", "\r\n")
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".pylite-")
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(text.encode("utf-8"))
            if path.exists():
                shutil.copymode(path, temporary)
            else:
                os.chmod(temporary, 0o644)
            os.replace(temporary, path)
        except BaseException:
            os.unlink(temporary)
            raise
        return {"version": version(path)}

    def create(self, relative, folder=False):
        path = self.item(relative)
        check_name(path.name)
        try:
            if folder:
                path.mkdir()
            else:
                path.open("x").close()
        except FileExistsError:
            raise Problem(f"There's already something called {path.name}.")
        return {"path": relative}

    def rename(self, relative, name):
        path = self.item(relative)
        check_name(name)
        target = path.with_name(name)
        same = target.exists() and path.exists() and os.path.samefile(path, target)
        if os.path.lexists(target) and not same:
            raise Problem(f"There's already something called {name}.")
        path.rename(target)
        return {"path": (Path(relative).parent / name).as_posix()}

    def delete(self, relative):
        path = self.item(relative)
        if path.is_dir() and not path.is_symlink():
            try:
                path.rmdir()
            except OSError:
                raise Problem(f"{path.name} has files in it. Delete those first.")
        else:
            path.unlink()
        return {}


def version(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return ""
    return f"{info.st_mtime_ns}-{info.st_size}"


def check_name(name):
    if not name.strip() or name in (".", "..") or any(c in '/\\:*?"<>|\0' for c in name):
        raise Problem('Names can\'t be empty or contain / \\ : * ? " < > |')


class App:
    def __init__(self, folder, config_path=None):
        self.config_path = config_path
        self.workspace = Workspace(folder)
        self.token = secrets.token_urlsafe(24)
        self.listeners = set()
        self.lock = threading.RLock()
        self.settings = dict(DEFAULTS)
        saved = load_config(config_path)
        self.settings.update({k: saved[k] for k in DEFAULTS if k in saved})
        self.terminals = {"run": Terminal("run", self.emit),
                          "shell": Terminal("shell", self.emit)}

    # Events to the page

    def emit(self, event):
        with self.lock:
            listeners = list(self.listeners)
        for listener in listeners:
            try:
                listener.put_nowait(event)
            except queue.Full:
                # Too far behind. Drop it: the page reconnects and catches up.
                with self.lock:
                    self.listeners.discard(listener)

    def listen(self):
        listener = queue.Queue(2000)
        # Hold both terminals still so no output is missed or repeated.
        with self.terminals["run"].lock, self.terminals["shell"].lock:
            for terminal in self.terminals.values():
                listener.put(terminal.snapshot())
            with self.lock:
                self.listeners.add(listener)
        return listener

    # Things the page can ask for

    def state(self, _):
        return {"folder": str(self.workspace.root), "name": self.workspace.root.name,
                "settings": self.settings, "python": ".".join(map(str, sys.version_info[:3]))}

    def list(self, body):
        return {"entries": self.workspace.list(body["path"])}

    def read(self, body):
        return self.workspace.read(body["path"])

    def write(self, body):
        return self.workspace.write(body["path"], body["text"], body.get("version"),
                                    body.get("crlf", False))

    def create(self, body):
        return self.workspace.create(body["path"], body.get("folder", False))

    def rename(self, body):
        return self.workspace.rename(body["path"], body["name"])

    def delete(self, body):
        return self.workspace.delete(body["path"])

    def check(self, body):
        return {"error": errors.check(body["text"])}

    def browse(self, body):
        path = Path(body.get("path") or self.workspace.root).expanduser().resolve()
        folders = []
        for entry in path.iterdir():
            if not entry.name.startswith(".") and entry.is_dir():
                folders.append({"name": entry.name, "path": str(entry)})
        folders.sort(key=lambda f: f["name"].lower())
        return {"path": str(path), "parent": str(path.parent), "home": str(Path.home()),
                "folders": folders}

    def open_folder(self, body):
        self.workspace = Workspace(body["path"])
        self.terminals["run"].stop()
        self.terminals["shell"].stop()
        self.save_config()
        return self.state(None)

    def save_settings(self, body):
        if body.get("theme") in ("dark", "light"):
            self.settings["theme"] = body["theme"]
        if isinstance(body.get("fontSize"), int):
            self.settings["fontSize"] = max(10, min(body["fontSize"], 32))
        self.save_config()
        return self.settings

    def save_config(self):
        if self.config_path:
            data = dict(self.settings, folder=str(self.workspace.root))
            try:
                Path(self.config_path).write_text(json.dumps(data, indent=2))
            except OSError as error:
                print("Couldn't save settings:", error)

    def python(self):
        """The folder's own virtual environment if it has one, else our Python."""
        for folder in (".venv", "venv"):
            for name in ("bin/python", "Scripts/python.exe"):
                path = self.workspace.root / folder / name
                if path.exists():
                    return str(path)
        return sys.executable

    def environment(self):
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        env["PATH"] = os.path.dirname(self.python()) + os.pathsep + env.get("PATH", "")
        return env

    def run(self, body):
        path = self.workspace.resolve(body["path"])
        if not path.is_file():
            raise Problem(f"{path.name} doesn't exist any more.", 404)

        def finished(code, output):
            return {"error": errors.from_output(output, str(path)) if code else None,
                    "path": body["path"]}

        self.terminals["run"].start([self.python(), str(path)], str(path.parent),
                                    self.environment(), finished)
        return {}

    def shell(self, _):
        if not self.terminals["shell"].running:
            command = [os.environ.get("COMSPEC", "cmd.exe")] if os.name == "nt" \
                else [os.environ.get("SHELL") or "/bin/sh"]
            self.terminals["shell"].start(command, str(self.workspace.root),
                                          self.environment())
        return {}

    def stop(self, body):
        self.terminals[body["term"]].stop()
        return {}

    def type(self, body):
        self.terminals[body["term"]].write(body["data"])
        return {}

    def resize(self, body):
        self.terminals[body["term"]].resize(int(body["rows"]), int(body["cols"]))
        return {}

    def close(self):
        for terminal in self.terminals.values():
            terminal.stop()


ACTIONS = {"state", "list", "read", "write", "create", "rename", "delete", "check",
           "browse", "open_folder", "save_settings", "run", "shell", "stop", "type",
           "resize"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    app = None

    def log_message(self, *args):
        pass

    @property
    def cookie_name(self):
        return f"pylite-{self.server.server_port}"

    def allowed(self):
        """Other websites must not be able to use PyLite to run code.

        Checking Host stops DNS rebinding, and the secret cookie stops the rest.
        """
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host") not in hosts:
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin not in {f"http://{h}" for h in hosts}:
            return False
        try:
            jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            return False
        value = jar[self.cookie_name].value if self.cookie_name in jar else ""
        return secrets.compare_digest(value.encode(), self.app.token.encode())

    def reply(self, status, data=b"", kind="application/json", headers=()):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlsplit(self.path)
        token = parse_qs(url.query).get("token", [""])[0]
        if url.path == "/" and secrets.compare_digest(token.encode(), self.app.token.encode()):
            cookie = f"{self.cookie_name}={token}; Path=/; HttpOnly; SameSite=Strict"
            return self.reply(303, headers=[("Location", "/"), ("Set-Cookie", cookie)])
        if not self.allowed():
            return self.reply(403, b"This PyLite link has expired. Use the link printed "
                                   b"when you started PyLite.", "text/plain")
        if url.path == "/events":
            return self.events()
        path = (STATIC / (url.path.lstrip("/") or "index.html")).resolve()
        if STATIC.resolve() not in path.parents or not path.is_file():
            return self.reply(404, b"Not found", "text/plain")
        self.reply(200, path.read_bytes(), TYPES.get(path.suffix, "text/plain"))

    def events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        listener = self.app.listen()
        try:
            while listener in self.app.listeners or not listener.empty():
                try:
                    message = f"data: {json.dumps(listener.get(timeout=10))}\n\n"
                except queue.Empty:
                    message = ": still here\n\n"
                self.wfile.write(message.encode())
        except OSError:
            pass  # the page was closed
        finally:
            with self.app.lock:
                self.app.listeners.discard(listener)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY or length < 0:
            self.close_connection = True
            return self.reply(413, {"message": "That's too big."})
        raw = self.rfile.read(length)
        if not self.allowed():
            return self.reply(403, {"message": "This page has expired. Restart PyLite."})
        action = urlsplit(self.path).path.replace("/api/", "", 1)
        if action not in ACTIONS:
            return self.reply(404, {"message": "Unknown action."})
        try:
            result = getattr(self.app, action)(json.loads(raw or b"{}"))
        except Problem as problem:
            return self.reply(problem.status, {"message": str(problem)})
        except PermissionError:
            return self.reply(403, {"message": "Your computer doesn't allow access to that."})
        except OSError as error:
            return self.reply(400, {"message": error.strerror or str(error)})
        except (KeyError, TypeError, ValueError):
            return self.reply(400, {"message": "PyLite didn't understand that."})
        self.reply(200, result)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


def make_server(app, port=0):
    handler = type("PyLiteHandler", (Handler,), {"app": app})
    return Server(("127.0.0.1", port), handler)


def load_config(path):
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def first_folder(config):
    """The folder from last time, or a new ~/PyLite with a starter program in it."""
    saved = config.get("folder")
    if isinstance(saved, str) and os.path.isdir(saved):
        return saved
    folder = Path.home() / "PyLite"
    if not folder.exists():
        folder.mkdir()
        (folder / "hello.py").write_text(STARTER)
    return folder


def open_browser(url):
    if sys.platform == "darwin":
        subprocess.run(["open", url], check=False)
    else:
        webbrowser.open(url)


def main():
    parser = argparse.ArgumentParser(prog="PyLite", description="A Python editor for beginners.")
    parser.add_argument("folder", nargs="?", help="folder to open")
    parser.add_argument("--port", type=int, default=0, help="port to use (default: any free one)")
    parser.add_argument("--no-browser", action="store_true", help="only print the link")
    args = parser.parse_args()

    config_path = Path(os.environ.get("PYLITE_CONFIG") or Path.home() / ".pylite.json")
    try:
        app = App(args.folder or first_folder(load_config(config_path)), config_path)
        server = make_server(app, args.port)
    except (Problem, OSError) as error:
        sys.exit(f"PyLite couldn't start: {error}")

    url = f"http://127.0.0.1:{server.server_port}/?token={app.token}"
    print(f"PyLite is running. If your browser doesn't open, use this link:\n\n  {url}\n\n"
          "Keep this window open. Press Ctrl+C here to quit.", flush=True)
    if not args.no_browser:
        open_browser(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBye!")
    finally:
        app.close()
        server.server_close()
