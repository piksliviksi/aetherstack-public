#!/bin/sh
set -eu

INSTALL_DIR="${KRATT_INSTALL_DIR:-${INSTALL_DIR:-$HOME/.local/bin}}"
SYNTHETIC_URL="${KRATT_SYNTHETIC_URL:-https://raw.githubusercontent.com/piksliviksi/aetherstack-public/main/kratt-synthetic-cli/kratt_synthetic.py}"
TARGET="$INSTALL_DIR/kratt-synthetic"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required (Python 3.10+)." >&2
  exit 1
fi

if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
  PYVER="$(python3 -c 'import sys; print(".".join(map(str, sys.version_info[:3])))')"
  echo "Error: Python 3.10+ is required (found $PYVER)." >&2
  exit 1
fi

mkdir -p "$INSTALL_DIR"
TMP_FILE="$(mktemp "$INSTALL_DIR/.kratt-synthetic.XXXXXX")"
trap 'rm -f "$TMP_FILE"' EXIT INT TERM

if command -v curl >/dev/null 2>&1; then
  curl -fsSL "$SYNTHETIC_URL" -o "$TMP_FILE"
elif command -v wget >/dev/null 2>&1; then
  wget -qO "$TMP_FILE" "$SYNTHETIC_URL"
else
  echo "Error: curl or wget is required to download kratt-synthetic." >&2
  exit 1
fi

chmod +x "$TMP_FILE"
mv "$TMP_FILE" "$TARGET"
trap - EXIT INT TERM

VERSION="$("$TARGET" --version)"
echo "Installed $VERSION -> $TARGET"

case ":$PATH:" in
  *":$INSTALL_DIR:"*) ;;
  *)
    echo ""
    echo "Note: $INSTALL_DIR is not in your PATH. Add it with:"
    echo "  export PATH=\"$INSTALL_DIR:\$PATH\""
    ;;
esac

echo ""
echo "Quick start:"
echo "  CLI:    kratt-synthetic . --fail-on medium"
echo "  SARIF:  kratt-synthetic . --sarif > kratt-synthetic.sarif"
echo "  MCP:    claude mcp add kratt-synthetic -- kratt-synthetic --mcp"
