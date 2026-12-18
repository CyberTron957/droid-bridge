#!/usr/bin/env python3
"""Build helper/ into helper/droidbridgehelper.apk without Gradle (javac + d8 + aapt2 + apksigner)."""

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "android"))
from build import find_javac, find_sdk  # noqa: E402

BUILD = HERE / "build"
OUT = HERE / "droidbridgehelper.apk"
KEYSTORE = HERE / "debug.keystore"


def run(cmd, **kw):
    r = subprocess.run([str(c) for c in cmd], **kw)
    if r.returncode != 0:
        sys.exit(f"failed: {Path(str(cmd[0])).name}")
    return r


def main():
    javac = find_javac()
    jar, d8 = find_sdk()
    bt = d8.parent
    aapt2, zipalign, apksigner = bt / "aapt2", bt / "zipalign", bt / "apksigner"
    keytool = javac.parent / "keytool"

    shutil.rmtree(BUILD, ignore_errors=True)
    classes = BUILD / "classes"
    classes.mkdir(parents=True)
    run([javac, "--release", "11", "-nowarn", "-cp", jar, "-d", classes, *sorted((HERE / "src").rglob("*.java"))])
    run([d8, "--min-api", "29", "--lib", jar, "--output", BUILD, *sorted(classes.rglob("*.class"))])

    manifest_apk = BUILD / "manifest.apk"
    run([aapt2, "link", "-o", manifest_apk, "--manifest", HERE / "AndroidManifest.xml", "-I", jar,
         "--min-sdk-version", "29", "--target-sdk-version", "34", "--version-code", "1", "--version-name", "1.0"])

    unsigned = BUILD / "unsigned.apk"
    with zipfile.ZipFile(manifest_apk) as src, zipfile.ZipFile(unsigned, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item.filename))
        dst.write(BUILD / "classes.dex", "classes.dex")

    aligned = BUILD / "aligned.apk"
    run([zipalign, "-f", "4", unsigned, aligned])

    if not KEYSTORE.exists():
        run([keytool, "-genkeypair", "-keystore", KEYSTORE, "-alias", "androiddebugkey", "-storepass", "android",
             "-keypass", "android", "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
             "-dname", "CN=Android Debug,O=Android,C=US"])
    run([apksigner, "sign", "--ks", KEYSTORE, "--ks-pass", "pass:android", "--key-pass", "pass:android",
         "--out", OUT, aligned])
    print(f"built {OUT.relative_to(ROOT)} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
