#!/bin/sh
# Installs TESS Studio for the current user (no root needed) and adds it to the menu.
#   ./install.sh            install to ~/.local/share/tess-studio
#   ./install.sh --remove   uninstall (your data and settings stay untouched)
set -e
SRC="$(dirname "$(readlink -f "$0")")"
DEST="${XDG_DATA_HOME:-$HOME/.local/share}/tess-studio"
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICONS="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps"
BIN="$HOME/.local/bin"
if [ "${1:-}" = "--remove" ]; then
  cd "$HOME"; rm -rf "$DEST" "$APPS/tess-studio.desktop" "$ICONS/tess-studio.png" "$BIN/tess-studio"
  echo "TESS Studio odinstalováno. Data a nastavení (~/.config/tess-studio) zůstala."
  exit 0
fi
rm -rf "$DEST"; mkdir -p "$DEST" "$APPS" "$ICONS" "$BIN"
cp -a "$SRC/." "$DEST/"
cp "$DEST/tess-studio.png" "$ICONS/tess-studio.png"
sed "s|^Exec=.*|Exec=\"$DEST/AppRun\"|" "$DEST/tess-studio.desktop" > "$APPS/tess-studio.desktop"
ln -sf "$DEST/AppRun" "$BIN/tess-studio"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS" >/dev/null 2>&1 || true
echo "Nainstalováno. Spusť „TESS Studio“ z nabídky aplikací nebo příkazem: tess-studio"
echo "Odinstalace: $DEST/install.sh --remove"
