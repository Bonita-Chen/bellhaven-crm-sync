#!/bin/bash
# Double-click in Finder: stops the dashboard (both modes). Changes no data.
cd "$(dirname "$0")" && exec /bin/bash scripts/stop.sh
