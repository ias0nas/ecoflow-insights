#!/bin/sh
# Removes EcoFlow Insights from this Mac or Linux computer. Your recordings stay.
set -eu

FOLDER="$HOME/.ecoflow-insights"
APP="$FOLDER/app"

if [ "$(id -u)" -eq 0 ]; then
    echo "Please run this without sudo. It asks for your password when needed." >&2
    exit 1
fi
if "$APP/bin/python" -c "import ecoflow_insights" 2>/dev/null; then
    exec "$APP/bin/ecoflow-insights" uninstall "$@"
fi

# The program is not there, or it was deleted by hand
case "$(uname)" in
    Darwin) SERVICE=/Library/LaunchDaemons/com.ecoflow-insights.web.plist ;;
    *) SERVICE="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/ecoflow-insights-web.service" ;;
esac
if [ -e "$SERVICE" ]; then
    echo "This computer still tries to start EcoFlow Insights, but the program is not in $APP." >&2
    echo "If another user of this computer installed it, only they can remove it." >&2
    echo "Otherwise run ./install.sh to repair it, then this again." >&2
    exit 1
fi
echo "EcoFlow Insights is not installed here."
if [ -e "$FOLDER/insights.db" ]; then
    echo "There are recordings in $FOLDER."
fi
