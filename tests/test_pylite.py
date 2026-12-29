import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pylite import errors
from pylite.server import App, Problem, Workspace, make_server
from pylite.terminal import HAS_PTY, Terminal


class Files(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "work"
        self.root.mkdir()
        self.space = Workspace(self.root)

    def test_save_is_exact(self):
        self.space.write("a.py", "x = 1\n", None)
        self.assertEqual((self.root / "a.py").read_bytes(), b"x = 1\n")
        self.assertEqual(os.listdir(self.root), ["a.py"])

    def test_windows_line_endings_survive(self):
        (self.root / "a.py").write_bytes(b"a\r\nb\r\n")
        opened = self.space.read("a.py")
        self.assertEqual(opened["text"], "a\nb\n")
        self.space.write("a.py", opened["text"], opened["version"], opened["crlf"])
        self.assertEqual((self.root / "a.py").read_bytes(), b"a\r\nb\r\n")

    def test_wont_overwrite_outside_changes(self):
        (self.root / "a.py").write_text("one")
        opened = self.space.read("a.py")
        (self.root / "a.py").write_text("changed elsewhere")
        with self.assertRaises(Problem) as caught:
            self.space.write("a.py", "mine", opened["version"])
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual((self.root / "a.py").read_text(), "changed elsewhere")

    def test_create_and_rename_never_replace(self):
        (self.root / "a.py").write_text("A")
        (self.root / "b.py").write_text("B")
        self.assertRaises(Problem, self.space.create, "a.py")
        self.assertRaises(Problem, self.space.rename, "a.py", "b.py")
        self.assertEqual((self.root / "b.py").read_text(), "B")
        self.assertEqual(self.space.rename("a.py", "c.py"), {"path": "c.py"})

    def test_stays_inside_folder(self):
        (self.root.parent / "secret").write_text("s")
        os.symlink(self.root.parent, self.root / "link")
        for path in ("../secret", str(self.root.parent / "secret"), "link/secret"):
            self.assertRaises(Problem, self.space.read, path)
            self.assertRaises(Problem, self.space.write, path, "x", None)
            self.assertRaises(Problem, self.space.delete, path)
        for path in ("", ".", ".."):
            self.assertRaises(Problem, self.space.delete, path)
        self.assertRaises(Problem, self.space.rename, "link", "../x")

    def test_binary_file_is_refused(self):
        (self.root / "i.png").write_bytes(bytes(range(256)))
        self.assertRaises(Problem, self.space.read, "i.png")

    def test_full_folder_is_not_deleted(self):
        (self.root / "d").mkdir()
        (self.root / "d" / "x.py").write_text("")
        self.assertRaises(Problem, self.space.delete, "d")
        self.space.delete("d/x.py")
        self.space.delete("d")
        self.assertEqual(self.space.list(""), [])


class Errors(unittest.TestCase):
    def test_check(self):
        self.assertIsNone(errors.check("print('hi')\n"))
        self.assertEqual(errors.check("x = 1\nif x\n  pass\n")["line"], 2)
        self.assertIn("indented", errors.check("if 1:\nx = 2\n")["help"])

    def test_missing_package_names_the_right_one(self):
        output = ('Traceback (most recent call last):\n  File "/work/a.py", line 7, in <module>\n'
                  "    import cv2\nModuleNotFoundError: No module named 'cv2'\n")
        error = errors.from_output(output, "/work/a.py")
        self.assertEqual(error["line"], 7)
        self.assertIn("pip install opencv-python", error["help"])

    def test_no_traceback(self):
        self.assertIsNone(errors.from_output("File not found: oops\r\n", "/a.py"))


class Terminals(unittest.TestCase):
    use_pty = HAS_PTY

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = temp.name
        self.path = os.path.join(temp.name, "it's a test.py")
        self.exit = threading.Event()
        self.last = None
        self.terminal = Terminal("run", self.on_event, self.use_pty)
        self.addCleanup(self.terminal.stop)

    def on_event(self, event):
        if event["type"] == "exit":
            self.last = event
            self.exit.set()

    def run_code(self, code):
        Path(self.path).write_text(code, encoding="utf-8")
        self.exit.clear()
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        self.terminal.start([sys.executable, self.path], self.folder, env,
                            lambda code, out: {"error": errors.from_output(out, self.path)})

    def wait_for(self, text):
        end = time.time() + 5
        while text not in self.terminal.buffer:
            self.assertLess(time.time(), end, repr(self.terminal.buffer))
            time.sleep(0.01)

    def test_input(self):
        self.run_code("n = input('Name? ')\nprint('Hi', n.upper(), '\\u2603')\n")
        self.wait_for("Name? ")
        self.terminal.write("samx\x7f\r")
        self.assertTrue(self.exit.wait(5))
        self.assertIn("Hi SAM \u2603\r\n", self.terminal.buffer)
        self.assertEqual(self.last["code"], 0)

    def test_all_output_arrives(self):
        self.run_code("for i in range(20000): print(i)\nprint('the end')\n")
        self.assertTrue(self.exit.wait(20))
        self.assertTrue(self.terminal.buffer.endswith("19999\r\nthe end\r\n"))

    def test_error_line(self):
        self.run_code("def f():\n    return 1 / 0\n\nf()\n")
        self.assertTrue(self.exit.wait(5))
        self.assertEqual(self.last["error"]["kind"], "ZeroDivisionError")
        self.assertEqual(self.last["error"]["line"], 2)
        self.assertTrue(self.last["error"]["help"])

    def test_error_inside_library_points_at_your_line(self):
        self.run_code("import json\n\njson.loads('{')\n")
        self.assertTrue(self.exit.wait(5))
        self.assertEqual(self.last["error"]["line"], 3)

    def test_stop_endless_loop_and_run_again(self):
        self.run_code("while True: print('spam')\n")
        self.wait_for("spam")
        started = time.time()
        self.run_code("print('second')\n")
        self.wait_for("second\r\n")
        self.assertLess(time.time() - started, 4)
        self.assertEqual(self.terminal.buffer, "second\r\n")


class PipeTerminals(Terminals):
    """The fallback used on Windows."""
    use_pty = False


@unittest.skipUnless(HAS_PTY, "needs a real terminal")
class Shell(unittest.TestCase):
    def test_is_a_real_terminal(self):
        terminal = Terminal("shell", lambda event: None)
        self.addCleanup(terminal.stop)
        terminal.resize(33, 101)
        terminal.start(["/bin/sh"], "/", dict(os.environ, PS1="$ "))
        # "ready-42" is printed by the program that Ctrl+C has to stop.
        terminal.write("tty; stty size; sh -c 'echo ready-$((40+2)); exec sleep 30'\r")
        end = time.time() + 5
        while "ready-42" not in terminal.buffer and time.time() < end:
            time.sleep(0.02)
        self.assertIn("/dev/", terminal.buffer)
        self.assertIn("33 101", terminal.buffer)
        self.assertIn("ready-42", terminal.buffer)
        terminal.write("\x03echo still-$((40+2))\r")
        while "still-42" not in terminal.buffer and time.time() < end:
            time.sleep(0.02)
        self.assertIn("still-42", terminal.buffer)


class Security(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = App(temp.name)
        self.server = make_server(self.app)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.host = f"127.0.0.1:{self.server.server_port}"
        self.cookie = f"pylite-{self.server.server_port}={self.app.token}"

    def ask(self, method, path, **headers):
        connection = http.client.HTTPConnection(self.host, timeout=5)
        self.addCleanup(connection.close)
        body = json.dumps({"path": ""}) if method == "POST" else None
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        return response.status, response.read()

    def test_needs_the_secret(self):
        self.assertEqual(self.ask("POST", "/api/list")[0], 403)
        self.assertEqual(self.ask("GET", "/")[0], 403)
        self.assertEqual(self.ask("GET", "/events", Cookie="pylite-1=no")[0], 403)
        self.assertEqual(self.ask("GET", "/?token=" + self.app.token)[0], 303)
        self.assertEqual(self.ask("POST", "/api/list", Cookie=self.cookie)[0], 200)

    def test_other_sites_are_refused(self):
        for bad in ({"Origin": "http://evil.example"}, {"Host": "evil.example"}):
            self.assertEqual(self.ask("POST", "/api/list", Cookie=self.cookie, **bad)[0], 403)

    def test_static_files_only(self):
        self.assertEqual(self.ask("GET", "/../server.py", Cookie=self.cookie)[0], 404)
        self.assertEqual(self.ask("POST", "/api/close", Cookie=self.cookie)[0], 404)


if __name__ == "__main__":
    unittest.main()
