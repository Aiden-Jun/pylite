"""Starts a finished PyLite and uses it like the web page does.

    python windows/check.py dist/PyLite.exe
"""
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

PROGRAM = '''import sqlite3, ssl, sys, tkinter
name = input("Name? ")
print("Hi", name, 6 * 7, "\\u2603")
print("prefix", sys.prefix)
print(1 + "a")
'''


class Page:
    def __init__(self, link):
        self.port, token = re.search(r":(\d+)/\?token=(\S+)", link).groups()
        reply = self.request("GET", "/?token=" + token)
        self.cookie = reply.getheader("Set-Cookie").split(";")[0]
        assert b"PyLite" in self.request("GET", "/").read()
        self.text = {"run": "", "shell": ""}
        self.ended = {}
        events = self.request("GET", "/events")
        threading.Thread(target=self.listen, args=(events,), daemon=True).start()

    def request(self, method, path, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", int(self.port), timeout=30)
        connection.request(method, path, body, {"Cookie": getattr(self, "cookie", "")})
        return connection.getresponse()

    def call(self, action, **body):
        reply = self.request("POST", "/api/" + action, json.dumps(body))
        data = json.loads(reply.read())
        assert reply.status == 200, data
        return data

    def listen(self, events):
        for line in events:
            if line.startswith(b"data: "):
                event = json.loads(line[6:])
                if event["type"] == "output":
                    self.text[event["term"]] += event["data"]
                elif event["type"] == "exit":
                    self.ended[event["term"]] = event

    def wait(self, ready, what):
        end = time.time() + 30
        while not ready():
            assert time.time() < end, f"no {what}: {self.text} {self.ended}"
            time.sleep(0.05)
        print("ok:", what, flush=True)


def main():
    command = [os.path.abspath(part) if os.path.exists(part) else part for part in sys.argv[1:]]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        folder = Path(temp).resolve() / "my work"  # a space, to test quoting
        folder.mkdir()
        (folder / "hello.py").write_text(PROGRAM, encoding="utf-8")
        env = dict(os.environ, PYLITE_CONFIG=str(Path(temp, "settings.json")),
                   PYTHONHOME="", PYTHONPATH="")
        started = time.time()
        app = subprocess.Popen([*command, str(folder), "--no-browser"], env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
        try:
            link = next(line for line in app.stdout if "token=" in line)
            print(f"ok: started in {time.time() - started:.1f}s", flush=True)
            page = Page(link)
            assert page.call("state")["folder"] == str(folder)
            page.call("run", path="hello.py")
            page.wait(lambda: "Name? " in page.text["run"], "asks for input")
            page.call("type", term="run", data="Sam\r")
            page.wait(lambda: "run" in page.ended, "program finished")
            print(page.text["run"].encode("ascii", "replace").decode())
            assert "Hi Sam 42 \u2603" in page.text["run"]
            assert page.ended["run"]["error"]["line"] == 5, page.ended
            page.call("shell")
            python = "python" if os.name == "nt" else "python3"
            page.call("type", term="shell", data=f'{python} -m pip --version\r')
            page.wait(lambda: "pip " in page.text["shell"].replace("pip --version", ""), "terminal has pip")
            page.call("type", term="shell", data="echo caf\u00e9\r")
            time.sleep(1)
            print(page.text["shell"].encode("ascii", "backslashreplace").decode())
        finally:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(app.pid)], capture_output=True)
            app.terminate()
            app.wait(10)
    print("PyLite works.")


if __name__ == "__main__":
    main()
