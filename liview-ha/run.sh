#!/usr/bin/with-contenv bash
# with-contenv uebernimmt die Container-Umgebung (TZ, SUPERVISOR_TOKEN) aus s6.
set -e
echo "liview-ha startet"
exec /opt/venv/bin/python -m app.main
