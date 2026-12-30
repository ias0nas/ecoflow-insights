#!/bin/sh
# Installs or updates EcoFlow Insights on this Mac or Linux computer. Run it again to update.
# --no-recording installs only the dashboard. More options: README.md
set -eu

APP="$HOME/.ecoflow-insights/app"
SOURCE=$(cd "$(dirname "$0")" && pwd)

case "$(uname)" in
    Darwin | Linux) ;;
    *)
        echo "This installer only supports macOS and Linux for now." >&2
        exit 1
        ;;
esac
if [ "$(id -u)" -eq 0 ]; then
    echo "Please run this without sudo. It asks for your password when needed." >&2
    exit 1
fi

PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null; then
    echo "Installing uv, which manages Python..."
    if command -v curl >/dev/null; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
    elif command -v wget >/dev/null; then
        wget -qO- https://astral.sh/uv/install.sh | sh
    else
        echo "This needs curl or wget. Install one of them first, for example: sudo apt install curl" >&2
        exit 1
    fi
fi

mkdir -p "$HOME/.ecoflow-insights"
chmod 700 "$HOME/.ecoflow-insights" # also if it was made by hand: the recording shows when people are home
if ! "$APP/bin/python" -c "import sys; sys.exit(sys.prefix == sys.base_prefix)" 2>/dev/null; then
    echo "Setting up Python..."
    # --clear, because a damaged one can still be there. Only the program is in that folder.
    uv venv --quiet --clear --python-preference only-managed --python 3.13 "$APP"
fi
echo "Installing EcoFlow Insights..."
# Exactly the library versions this release was tested with, then the program itself
LOCKED=$(mktemp)
trap 'rm -f "$LOCKED"' EXIT
uv export --quiet --frozen --no-dev --no-emit-project --project "$SOURCE" --output-file "$LOCKED" >/dev/null
uv pip install --quiet --python "$APP/bin/python" --requirements "$LOCKED"
uv pip install --quiet --python "$APP/bin/python" --no-deps --reinstall-package ecoflow-insights "$SOURCE"
rm -f "$LOCKED"

exec "$APP/bin/ecoflow-insights" install "$@"
