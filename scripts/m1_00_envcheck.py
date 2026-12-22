"""M1-a: environment check. Prints facts only; touches no mouse, keyboard or network."""
import importlib.metadata as md
import os
import platform
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _win import primary_size, set_dpi_awareness, virtual_rect  # noqa: E402

print(set_dpi_awareness())  # first, before any UI library is imported

import psutil  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

ok_py = sys.version_info[:2] == (3, 12) and platform.architecture()[0] == "64bit"
print("python", platform.python_version(), platform.architecture()[0], "OK" if ok_py else "WARN: use 3.12 x64")
print("venv", sys.prefix != sys.base_prefix, sys.executable)

build = sys.getwindowsversion().build
print("windows build", build, "| WGC MinUpdateInterval likely supported:", build >= 26100)

missing = 0
for pkg in ["google-genai", "moonshine-voice", "windows-capture", "uiautomation", "numpy",
            "opencv-python", "pydantic", "python-dotenv", "psutil", "pytest"]:
    try:
        print(f"  {pkg:16} {md.version(pkg)}")
    except md.PackageNotFoundError:
        missing += 1
        print(f"  {pkg:16} MISSING")

print("primary", primary_size(), "virtual", virtual_rect())
print("cpu", psutil.cpu_count(), "ram_gb", round(psutil.virtual_memory().total / 2**30, 1))

for _k in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
    if os.environ.get(_k):
        print(f"WARN: {_k} is set in the environment and overrides .env")
load_dotenv()
print("GEMINI_API_KEY present:", bool(os.getenv("GEMINI_API_KEY")))  # never print the key
if os.getenv("GOOGLE_API_KEY"):
    print("WARN: GOOGLE_API_KEY is also set; the SDK will use it instead of GEMINI_API_KEY")

print("RESULT:", "OK" if ok_py and not missing else "FIX THE LINES ABOVE")
