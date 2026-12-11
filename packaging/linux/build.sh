#!/usr/bin/env bash
# Builds TauFit for Linux (x86_64):
#   build/TauFit-x86_64.AppImage   one file: download, allow executing, run
#   build/TauFit-linux-x86_64.tar.gz   same app + install.sh (no FUSE needed)
#
# Python comes from python-build-standalone (relocatable CPython), so the result
# needs no system Python. Runs on glibc 2.17+ distributions (Ubuntu 18.04+, Fedora, Debian…).
set -euo pipefail

PBS_TAG="${PBS_TAG:-20261124}"
PY_VERSION="${PY_VERSION:-3.12.16}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BUILD="$ROOT/build"
APPDIR="$BUILD/AppDir"
VERSION="${TAUFIT_VERSION:-1.0.0}"
mkdir -p "$BUILD"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr"

# 1) Relocatable Python
PY_TGZ="$BUILD/cpython-$PY_VERSION+$PBS_TAG-x86_64-unknown-linux-gnu-install_only.tar.gz"
if [ ! -f "$PY_TGZ" ]; then
  url="https://github.com/astral-sh/python-build-standalone/releases/download/$PBS_TAG/$(basename "$PY_TGZ")"
  if ! curl -fsSL "$url" -o "$PY_TGZ"; then
    # Pinned build missing: find the newest 3.12 from the latest release page.
    tag="$(curl -fsSI https://github.com/astral-sh/python-build-standalone/releases/latest | sed -n 's|^location: .*/tag/\([0-9]*\).*|\1|ip' | tr -d '\r')"
    name="$(curl -fsSL "https://github.com/astral-sh/python-build-standalone/releases/expanded_assets/$tag" \
            | grep -o "cpython-3\.12\.[0-9]*+$tag-x86_64-unknown-linux-gnu-install_only\.tar\.gz" | sort -uV | tail -1)"
    PY_TGZ="$BUILD/$name"
    curl -fsSL "https://github.com/astral-sh/python-build-standalone/releases/download/$tag/$name" -o "$PY_TGZ"
  fi
fi
tar -xzf "$PY_TGZ" -C "$APPDIR/usr"          # creates usr/python
PY="$APPDIR/usr/python/bin/python3"

# 2) Libraries
"$PY" -m pip install --upgrade --no-warn-script-location pip
"$PY" -m pip install --no-warn-script-location -r "$ROOT/requirements.txt"

# 2b) Small X11 libraries Qt needs for its window but many systems lack
#     (e.g. libxcb-cursor0). Taken from the build system (Ubuntu 22.04 in CI) for
#     broad compatibility. If unavailable, TauFit falls back to a browser window.
mkdir -p "$APPDIR/usr/lib"
DEBS="$(mktemp -d)"
if (cd "$DEBS" && apt-get download libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 \
        libxcb-render-util0 libxkbcommon-x11-0 libxcb-util1 >/dev/null 2>&1); then
  for deb in "$DEBS"/*.deb; do dpkg-deb -x "$deb" "$DEBS/x"; done
  find "$DEBS/x" -name "*.so*" \( -type f -o -type l \) -exec cp -a {} "$APPDIR/usr/lib/" \;
  echo "Přibaleny knihovny X11: $(ls "$APPDIR/usr/lib" | tr '\n' ' ')"
else
  echo "VAROVÁNÍ: knihovny X11 se nepodařilo stáhnout; vlastní okno bude záviset na systému."
fi
rm -rf "$DEBS"

# 3) Application
mkdir -p "$APPDIR/usr/app"
cp -r "$ROOT/taufit.py" "$ROOT/CTI_ME.md" "$ROOT/requirements.txt" "$ROOT/engines" "$ROOT/web" "$APPDIR/usr/app/"
find "$APPDIR" -name "__pycache__" -type d -prune -exec rm -rf {} +
# Precompile once: the AppImage is read-only at run time.
"$PY" -m compileall -q -j 0 "$APPDIR/usr/app" "$APPDIR/usr/python/lib" >/dev/null || true

cp "$ROOT/packaging/linux/AppRun" "$APPDIR/AppRun"
chmod +x "$APPDIR/AppRun"
cp "$ROOT/packaging/linux/taufit.desktop" "$APPDIR/taufit.desktop"
cp "$ROOT/packaging/linux/taufit.png" "$APPDIR/taufit.png"
cp "$ROOT/packaging/linux/taufit.png" "$APPDIR/.DirIcon"

# 4) Smoke test of the bundle: imports, synthetic orbit fit, server start + quit.
"$PY" -X utf8 -c "import numpy, scipy, astropy, matplotlib, lightkurve, astroquery; print('imports ok', numpy.__version__, lightkurve.__version__)"
rm -rf "$BUILD/demo_fit"
"$PY" -X utf8 "$APPDIR/usr/app/engines/run_engine.py" fittovani_orbit_kompaktni.py --demo --root "$BUILD" --out "$BUILD/demo_fit" --quiet
"$PY" -X utf8 "$ROOT/tests/check_server.py"
# Vlastní okno (Qt) zevnitř balíčku, pokud je k dispozici virtuální displej. Nezávazné:
# stroj bez grafických knihoven okno neotevře a TauFit pak použije náhradní okno.
if command -v xvfb-run >/dev/null 2>&1; then
  out="$(LD_LIBRARY_PATH="$APPDIR/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" TAUFIT_WINDOW_SELFTEST=1 \
         timeout -k 10 180 xvfb-run -a "$PY" -X utf8 "$APPDIR/usr/app/taufit.py" --port 0 --state-dir "$BUILD/okno-test" 2>&1 || true)"
  echo "$out" | grep "TAUFIT-SELFTEST" || echo "VAROVÁNÍ: test vlastního okna nic nevrátil"
  echo "$out" | grep -q '"api": true' && echo "Vlastní okno: OK" || echo "::warning::Vlastní okno se v testu neotevřelo (použije se náhradní okno)."
  # Proces okna (Qt WebEngine) může po vypršení času ještě chvíli zapisovat do své složky:
  # ukončit ho a mazat opakovaně. Úklid testovací složky nesmí shodit sestavení.
  pkill -f "$BUILD/okno-test" 2>/dev/null || true
  for attempt in 1 2 3 4 5; do
    rm -rf "$BUILD/okno-test" 2>/dev/null && break
    sleep 2
  done
  [ -e "$BUILD/okno-test" ] && echo "::warning::Testovací složku okna se nepodařilo smazat (nevadí)." || true
fi
find "$APPDIR/usr/app" -name "__pycache__" -path "*tests*" -prune -exec rm -rf {} + 2>/dev/null || true

# 5) AppImage
TOOL="$BUILD/appimagetool-x86_64.AppImage"
if [ ! -f "$TOOL" ]; then
  curl -fsSL https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage -o "$TOOL"
  chmod +x "$TOOL"
fi
chmod -R a+rX "$APPDIR"
rm -f "$BUILD/TauFit-x86_64.AppImage"
ARCH=x86_64 VERSION="$VERSION" "$TOOL" --appimage-extract-and-run --no-appstream "$APPDIR" "$BUILD/TauFit-x86_64.AppImage"

# 6) Tarball alternative with installer script
rm -rf "$BUILD/taufit" && cp -a "$APPDIR" "$BUILD/taufit"
cp "$ROOT/packaging/linux/install.sh" "$BUILD/taufit/install.sh"
chmod +x "$BUILD/taufit/install.sh"
tar -C "$BUILD" -czf "$BUILD/TauFit-linux-x86_64.tar.gz" taufit
rm -rf "$BUILD/taufit"
echo "Hotovo:"
ls -lh "$BUILD/TauFit-x86_64.AppImage" "$BUILD/TauFit-linux-x86_64.tar.gz"
