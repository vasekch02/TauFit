#!/usr/bin/env bash
# Builds TESS Studio for Linux (x86_64):
#   build/TESS_Studio-x86_64.AppImage   one file: download, allow executing, run
#   build/TESS_Studio-linux-x86_64.tar.gz   same app + install.sh (no FUSE needed)
#
# Python comes from python-build-standalone (relocatable CPython), so the result
# needs no system Python. Runs on glibc 2.17+ distributions (Ubuntu 18.04+, Fedora, Debian…).
set -euo pipefail

PBS_TAG="${PBS_TAG:-20261124}"
PY_VERSION="${PY_VERSION:-3.12.16}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BUILD="$ROOT/build"
APPDIR="$BUILD/AppDir"
VERSION="${TESS_STUDIO_VERSION:-1.0.0}"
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

# 3) Application
mkdir -p "$APPDIR/usr/app"
cp -r "$ROOT/studio.py" "$ROOT/CTI_ME.md" "$ROOT/requirements.txt" "$ROOT/engines" "$ROOT/web" "$APPDIR/usr/app/"
find "$APPDIR" -name "__pycache__" -type d -prune -exec rm -rf {} +
# Precompile once: the AppImage is read-only at run time.
"$PY" -m compileall -q -j 0 "$APPDIR/usr/app" "$APPDIR/usr/python/lib" >/dev/null || true

cp "$ROOT/packaging/linux/AppRun" "$APPDIR/AppRun"
chmod +x "$APPDIR/AppRun"
cp "$ROOT/packaging/linux/tess-studio.desktop" "$APPDIR/tess-studio.desktop"
cp "$ROOT/packaging/linux/tess-studio.png" "$APPDIR/tess-studio.png"
cp "$ROOT/packaging/linux/tess-studio.png" "$APPDIR/.DirIcon"

# 4) Smoke test of the bundle: imports, synthetic orbit fit, server start + quit.
"$PY" -X utf8 -c "import numpy, scipy, astropy, matplotlib, lightkurve, astroquery; print('imports ok', numpy.__version__, lightkurve.__version__)"
rm -rf "$BUILD/demo_fit"
"$PY" -X utf8 "$APPDIR/usr/app/engines/run_engine.py" fittovani_orbit_kompaktni.py --demo --root "$BUILD" --out "$BUILD/demo_fit" --quiet
"$PY" -X utf8 "$ROOT/tests/check_server.py"
find "$APPDIR/usr/app" -name "__pycache__" -path "*tests*" -prune -exec rm -rf {} + 2>/dev/null || true

# 5) AppImage
TOOL="$BUILD/appimagetool-x86_64.AppImage"
if [ ! -f "$TOOL" ]; then
  curl -fsSL https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage -o "$TOOL"
  chmod +x "$TOOL"
fi
rm -f "$BUILD/TESS_Studio-x86_64.AppImage"
ARCH=x86_64 VERSION="$VERSION" "$TOOL" --appimage-extract-and-run --no-appstream "$APPDIR" "$BUILD/TESS_Studio-x86_64.AppImage"

# 6) Tarball alternative with installer script
rm -rf "$BUILD/tess-studio" && cp -a "$APPDIR" "$BUILD/tess-studio"
cp "$ROOT/packaging/linux/install.sh" "$BUILD/tess-studio/install.sh"
chmod +x "$BUILD/tess-studio/install.sh"
tar -C "$BUILD" -czf "$BUILD/TESS_Studio-linux-x86_64.tar.gz" tess-studio
rm -rf "$BUILD/tess-studio"
echo "Hotovo:"
ls -lh "$BUILD/TESS_Studio-x86_64.AppImage" "$BUILD/TESS_Studio-linux-x86_64.tar.gz"
