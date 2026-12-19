"""Open old .xls and .doc files: the scripts here read only .xlsx and .docx, so an old file is first
saved as a modern copy in a temporary folder by Word or Excel (office_convert.sh, macOS only).

    from legacy import modern
    path = modern(path)      # .xls -> temporary .xlsx, .doc -> temporary .docx, anything else unchanged

The original is never touched. The copy lives until the process ends.
"""
import atexit
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

MODERN = {".xls": ".xlsx", ".doc": ".docx"}
CONVERT = Path(__file__).resolve().parent / "office_convert.sh"


def modern(path):
    path = Path(path)
    new = MODERN.get(path.suffix.lower())
    if not new or not path.is_file():
        return path
    if sys.platform != "darwin":
        raise SystemExit(f"{path.name} is an old {path.suffix} file; save it as {new} first "
                         "(converting it here needs Word or Excel on macOS)")
    folder = Path(tempfile.mkdtemp(prefix="office-legacy-"))
    atexit.register(shutil.rmtree, folder, True)
    out = folder / (path.stem + new)
    p = subprocess.run(["zsh", str(CONVERT), str(path), str(out)], capture_output=True, text=True)
    if p.returncode != 0 or not out.is_file():
        raise SystemExit(f"couldn't convert {path.name} to {new}: {(p.stderr or p.stdout).strip()}")
    print(f"converted {path.name} to {new} with {'Excel' if new == '.xlsx' else 'Word'} (original untouched)",
          file=sys.stderr)
    return out
