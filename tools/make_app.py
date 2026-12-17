#!/usr/bin/env python3
"""Create ~/Applications/DroidBridge.app (a menu-bar-only wrapper around app.py)."""

import os
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = Path.home() / "Applications" / "DroidBridge.app"
# sys.prefix keeps the virtualenv path (resolving sys.executable's symlink drops the venv)
PY = Path(sys.prefix) / "bin" / "python"

PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Droid Bridge</string>
  <key>CFBundleDisplayName</key><string>Droid Bridge</string>
  <key>CFBundleIdentifier</key><string>com.pradhyun.droidbridge</string>
  <key>CFBundleVersion</key><string>1.0</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>DroidBridge</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
"""

LAUNCHER = f"""#!/bin/sh
cd "{ROOT}" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
exec "{PY}" "{ROOT / 'app.py'}" "$@"
"""


def main():
    (APP / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
    (APP / "Contents" / "Info.plist").write_text(PLIST)
    exe = APP / "Contents" / "MacOS" / "DroidBridge"
    exe.write_text(LAUNCHER)
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"created {APP}")


if __name__ == "__main__":
    main()
