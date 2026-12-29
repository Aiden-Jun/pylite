"""Turns Python errors into plain English for people who are new to it."""
import os
import re
import warnings

# Macs often have no plain `python` command.
PYTHON = "python" if os.name == "nt" else "python3"

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
FRAME = re.compile(r'^\s*File "(.+?)", line (\d+)', re.M)
LAST_LINE = re.compile(r"^([A-Za-z_][\w.]*)(?:: (.*))?$")

# Import names whose pip package is called something else.
PACKAGES = {"cv2": "opencv-python", "PIL": "pillow", "sklearn": "scikit-learn",
            "yaml": "pyyaml", "bs4": "beautifulsoup4", "serial": "pyserial"}


def check(source, filename="program.py"):
    """Return the first syntax error in `source` as a dict, or None."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compile(source, filename, "exec", dont_inherit=True)
    except SyntaxError as error:
        return {"line": error.lineno or 1, "column": error.offset or 1,
                "message": error.msg,
                "help": explain(type(error).__name__, error.msg or "")}
    except (ValueError, RecursionError, MemoryError, OverflowError) as error:
        return {"line": 1, "column": 1, "message": str(error), "help": ""}
    return None


def from_output(output, path):
    """Find the error a program ended with, and the line in `path` it came from."""
    text = ANSI.sub("", output).replace("\r\n", "\n").rstrip()
    lines = text.split("\n")
    frames = list(FRAME.finditer(text))
    if not frames:
        return None
    after_frames = text.count("\n", 0, frames[-1].start())
    found = None
    for line in lines[after_frames + 1:]:
        match = LAST_LINE.match(line)
        if match:
            found = match
            break
    if not found:
        return None
    # Only frames from the final traceback, not an earlier one it was raised from.
    start = text.rfind("Traceback (most recent call last)", 0, frames[-1].start())
    target = os.path.realpath(path)
    line = None
    for frame in frames:
        if frame.start() > start and os.path.realpath(frame.group(1)) == target:
            line = int(frame.group(2))
    kind, message = found.group(1), found.group(2) or ""
    return {"kind": kind, "message": message, "line": line,
            "help": explain(kind, message)}


def explain(kind, message):
    kind = kind.rsplit(".", 1)[-1]
    quoted = re.findall(r"'([^']*)'", message)
    name = quoted[0] if quoted else ""

    if kind in ("ModuleNotFoundError", "ImportError") and message.startswith("No module"):
        module = name.split(".")[0]
        package = PACKAGES.get(module, module)
        return (f"Python can't find a module called {module}. Check the spelling. "
                f"If it's an extra package, open the Terminal tab and type: "
                f"{PYTHON} -m pip install {package}")
    if kind == "NameError":
        return (f"Python doesn't know what {name} is. Check the spelling and capital "
                f"letters, make sure you set it on an earlier line, and put quotes "
                f"around it if it's meant to be text.")
    if kind == "UnboundLocalError":
        return (f"{name} is used inside this function before it's given a value there.")
    if kind == "IndentationError":
        if "expected an indented block" in message:
            return ("The line above ends with a colon, so this line needs to be "
                    "indented. Press Tab at the start of it.")
        return ("The spaces at the start of this line don't line up with the lines "
                "around it.")
    if kind == "TabError":
        return "This file mixes tabs and spaces at the start of lines. Use only spaces."
    if kind == "SyntaxError":
        if "was never closed" in message:
            return "This bracket is opened but never closed. Add the matching one."
        if "unterminated" in message:
            return "This text is missing its closing quote."
        if "expected ':'" in message:
            return "This line needs a colon : at the end."
        if "Maybe you meant '=='" in message:
            return "Use == to compare two things. A single = sets a value."
        if "Missing parentheses in call to 'print'" in message:
            return "print needs brackets, like print(\"hello\")."
        return ("Python can't understand this line. Look for a missing bracket, quote, "
                "comma or colon, here or on the line above.")
    if kind == "TypeError":
        if "can only concatenate str" in message or "unsupported operand" in message:
            return ("These two values are different types, so they can't be combined. "
                    "Use int(...) to turn text into a number, or str(...) to turn a "
                    "number into text.")
        if "positional argument" in message:
            return "This function was given too many or too few values in its brackets."
        if "not callable" in message:
            return ("Only functions can be followed by round brackets. Check for a "
                    "variable with the same name as a function.")
        return "A value here is the wrong type for what you're doing with it."
    if kind == "ValueError":
        if "invalid literal for int()" in message or "could not convert" in message:
            return ("That text can't be turned into a number. If it came from input(), "
                    "it had something other than digits in it.")
        return "The type of this value is right, but the value itself doesn't work here."
    if kind == "IndexError":
        return ("You asked for an item past the end. Counting starts at 0, so a list of "
                "3 items has items 0, 1 and 2.")
    if kind == "KeyError":
        return f"The dictionary has no key {message}. Check the spelling."
    if kind == "AttributeError":
        if "NoneType" in message:
            return ("This value is None, meaning nothing. A function you called earlier "
                    "probably didn't return anything.")
        return "This kind of value doesn't have that feature. Check the name after the dot."
    if kind == "ZeroDivisionError":
        return "You can't divide by zero. Check the number after the / first."
    if kind == "FileNotFoundError":
        return "There's no file with that name in the folder your program runs in."
    if kind == "RecursionError":
        return "A function keeps calling itself and never stops."
    if kind == "EOFError":
        return "input() was waiting for text, but there was nothing more to read."
    if kind == "KeyboardInterrupt":
        return "The program was stopped with Ctrl+C."
    return ""
