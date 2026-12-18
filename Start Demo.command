#!/bin/bash
# Double-click in Finder: starts the dashboard in DEMO mode (synthetic data, safe).
cd "$(dirname "$0")" && exec /bin/bash scripts/launch.sh demo
