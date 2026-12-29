"""Runs programs in a terminal and streams what they print.

On macOS and Linux this is a real terminal (a pty). Windows has no pty in the
standard library, so there we use pipes and handle echo and backspace ourselves.
"""
import codecs
import os
import signal
import subprocess
import sys
import threading
import time

try:
    import fcntl
    import pty
    import select
    import struct
    import termios
    HAS_PTY = True
except ImportError:
    HAS_PTY = False

SCROLLBACK = 200_000  # characters kept so a reloaded page can catch up
CHUNK = 16_384
PAUSE = 0.008  # between reads, so `while True: print()` can't flood the page

# Makes the pty the program's controlling terminal, then becomes the program.
# Doing this in a helper avoids forking from a threaded server.
ATTACH = (
    "import fcntl,os,signal,sys,termios;"
    "signal.signal(signal.SIGINT,signal.SIG_DFL);"  # so Ctrl+C always works
    "fcntl.ioctl(0,termios.TIOCSCTTY,0);"
    "os.execvp(sys.argv[1],sys.argv[1:])"
)


class Terminal:
    """One terminal. `emit(event)` is called with output, start and exit events."""

    def __init__(self, name, emit, use_pty=HAS_PTY):
        self.name = name
        self.emit = emit
        self.use_pty = use_pty
        self.lock = threading.RLock()
        self.buffer = ""
        self.proc = None
        self.master = None
        self.size = (24, 80)
        self.line = ""
        self.generation = 0

    @property
    def running(self):
        return self.proc is not None

    def snapshot(self):
        with self.lock:
            return {"type": "snapshot", "term": self.name, "data": self.buffer,
                    "running": self.running}

    def start(self, command, cwd, env=None, on_exit=None):
        self.stop()
        with self.lock:
            self.generation += 1
            generation = self.generation
            self.buffer = ""
            self.line = ""
            env = dict(env or os.environ)
            if self.use_pty:
                proc, master, slave = self._spawn_pty(command, cwd, env)
            else:
                proc, master, slave = self._spawn_pipe(command, cwd, env), None, None
            self.proc, self.master = proc, master
            self.emit({"type": "start", "term": self.name})
        threading.Thread(target=self._pump, daemon=True,
                         args=(generation, proc, master, slave, on_exit)).start()

    def _spawn_pty(self, command, cwd, env):
        env["TERM"] = "xterm-256color"
        master, slave = pty.openpty()
        try:
            self._set_size(master)
            proc = subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", ATTACH, *command],
                stdin=slave, stdout=slave, stderr=slave,
                cwd=cwd, env=env, start_new_session=True)
        except Exception:
            os.close(master)
            os.close(slave)
            raise
        return proc, master, slave

    def _spawn_pipe(self, command, cwd, env):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, cwd=cwd, env=env, bufsize=0,
            creationflags=flags, start_new_session=os.name != "nt")

    def _pump(self, generation, proc, master, slave, on_exit):
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while True:
            if master is not None:
                # We hold the other end open, so nothing is lost when the
                # program exits: read until it is gone and the pty is empty.
                exited = proc.poll() is not None
                ready, _, _ = select.select([master], [], [], 0 if exited else 0.05)
                if not ready:
                    if exited:
                        break
                    continue
                try:
                    data = os.read(master, CHUNK)
                except OSError:
                    break
                if not data:  # macOS closes the terminal when the program exits
                    break
            else:
                data = proc.stdout.read(CHUNK)
                if not data:
                    break
            text = decoder.decode(data)
            if master is None:
                text = text.replace("\r\n", "\n").replace("\n", "\r\n")
            self._output(generation, text)
            time.sleep(PAUSE)
        code = proc.wait()
        with self.lock:
            if master is not None:
                os.close(master)
                os.close(slave)
            else:
                proc.stdin.close()
                proc.stdout.close()
            if generation != self.generation:
                return
            self.proc = self.master = None
            event = {"type": "exit", "term": self.name, "code": code}
            if on_exit:
                event.update(on_exit(code, self.buffer) or {})
            self.emit(event)

    def _output(self, generation, text):
        with self.lock:
            if text and generation == self.generation:
                self.buffer = (self.buffer + text)[-SCROLLBACK:]
                self.emit({"type": "output", "term": self.name, "data": text})

    def write(self, text):
        with self.lock:
            proc, master, generation = self.proc, self.master, self.generation
        if proc is None:
            return
        try:
            if master is not None:
                data = text.encode()
                while data:
                    data = data[os.write(master, data):]
            else:
                self._write_pipe(proc, generation, text)
        except OSError:
            pass  # the program finished while we were typing

    def _write_pipe(self, proc, generation, text):
        for char in text:
            if char in "\r\n":
                self._output(generation, "\r\n")
                line, self.line = self.line, ""
                proc.stdin.write((line + os.linesep).encode())
            elif char in "\x7f\b":
                if self.line:
                    self.line = self.line[:-1]
                    self._output(generation, "\b \b")
            elif char == "\x03":
                self.stop()
            elif char.isprintable():
                self.line += char
                self._output(generation, char)

    def resize(self, rows, cols):
        with self.lock:
            self.size = (max(2, min(rows, 500)), max(2, min(cols, 1000)))
            if self.master is not None:
                self._set_size(self.master)

    def _set_size(self, fd):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", *self.size, 0, 0))

    def stop(self):
        """Ask the program to quit, and insist if it doesn't."""
        proc = self.proc
        if proc is None:
            return
        self._signal(proc, signal.SIGTERM)
        if self.name == "shell" and os.name != "nt":
            self._signal(proc, signal.SIGHUP)  # shells ignore SIGTERM
        try:
            proc.wait(1)
        except subprocess.TimeoutExpired:
            self._signal(proc, getattr(signal, "SIGKILL", signal.SIGTERM))
            proc.wait(2)

    @staticmethod
    def _signal(proc, sig):
        if proc.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True)
            return
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass
