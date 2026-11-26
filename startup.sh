#!/bin/sh
# Starts the API on Azure App Service. Set once: Configuration > Startup Command: sh startup.sh
# (see README, Deploy). The packages come from the full zip, in packages/ next to this file.
set -e
cd "$(dirname "$0")"
export PYTHONPATH="$PWD/packages"
exec python -m fastapi run app/main.py --host 0.0.0.0 --port "${PORT:-8000}"
