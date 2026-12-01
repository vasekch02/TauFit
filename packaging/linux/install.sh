#!/bin/sh
# Installs TauFit for the current user (no root needed) and adds it to the menu.
#   ./install.sh            install to ~/.local/share/taufit
#   ./install.sh --remove   uninstall (your data and settings stay untouched)
set -e
SRC="$(dirname "$(readlink -f "$0")")"
DEST="${XDG_DATA_HOME:-$HOME/.local/share}/taufit"
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICONS="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps"
BIN="$HOME/.local/bin"
if [ "${1:-}" = "--remove" ]; then
  cd "$HOME"; rm -rf "$DEST" "$APPS/taufit.desktop" "$ICONS/taufit.png" "$BIN/taufit"
  echo "TauFit odinstalováno. Data a nastavení (~/.config/taufit) zůstala."
  exit 0
fi
rm -rf "$DEST"; mkdir -p "$DEST" "$APPS" "$ICONS" "$BIN"
cp -a "$SRC/." "$DEST/"
cp "$DEST/taufit.png" "$ICONS/taufit.png"
sed -e "s|^Exec=.*|Exec=\"$DEST/AppRun\"|" -e "s|^Icon=.*|Icon=$ICONS/taufit.png|" "$DEST/taufit.desktop" > "$APPS/taufit.desktop"
ln -sf "$DEST/AppRun" "$BIN/taufit"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS" >/dev/null 2>&1 || true
echo "Nainstalováno. Spusť „TauFit“ z nabídky aplikací nebo příkazem: taufit"
echo "Odinstalace: $DEST/install.sh --remove"
