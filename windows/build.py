"""Builds dist/PyLite.exe. Run it on Windows: python windows/build.py

The exe holds PyLite and a copy of the Python that runs this script, so people
don't need Python installed. It is compiled with the C# compiler in Windows.
"""
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from pylite import __version__

# Parts of Python that beginners' programs don't need.
SKIP = {"Doc", "include", "libs", "Scripts", "Tools", "Lib/test", "Lib/idlelib"}
SKIP_NAMES = {"__pycache__", "tests"}


def files(folder, prefix=""):
    """Every file to pack from a folder, as (path, name in the zip)."""
    for path in sorted(folder.iterdir()):
        name = prefix + path.name
        if name in SKIP or path.name in SKIP_NAMES or path.suffix == ".pdb":
            continue
        if name.startswith("Lib/site-packages/") and not name.startswith("Lib/site-packages/pip"):
            continue
        if path.is_dir():
            yield from files(path, name + "/")
        else:
            yield path, name


def pack(target, python):
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        archive.write(ROOT / "main.py", "main.py")
        for path, name in files(ROOT / "pylite"):
            archive.write(path, "pylite/" + name)
        for path, name in files(python):
            archive.write(path, "python/" + name)


def main():
    if os.name != "nt":
        sys.exit("PyLite.exe can only be built on Windows.")
    build, dist = ROOT / "build", ROOT / "dist"
    shutil.rmtree(build, ignore_errors=True)
    build.mkdir()
    dist.mkdir(exist_ok=True)
    pack(build / "payload.zip", Path(sys.base_prefix))
    info = build / "version.cs"
    info.write_text(f'[assembly: System.Reflection.AssemblyVersion("{__version__}.0")]\n'
                    '[assembly: System.Reflection.AssemblyTitle("PyLite")]\n'
                    '[assembly: System.Reflection.AssemblyProduct("PyLite")]\n')
    compiler = Path(os.environ["WINDIR"], "Microsoft.NET/Framework64/v4.0.30319/csc.exe")
    exe = dist / "PyLite.exe"
    subprocess.run([str(compiler), "/nologo", "/optimize", "/target:exe", "/platform:x64",
                    f"/out:{exe}", f"/win32icon:{HERE / 'PyLite.ico'}",
                    f"/resource:{build / 'payload.zip'},payload.zip",
                    "/r:System.IO.Compression.dll", "/r:System.IO.Compression.FileSystem.dll",
                    str(HERE / "PyLite.cs"), str(info)], check=True)
    print(f"Built {exe} ({exe.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
