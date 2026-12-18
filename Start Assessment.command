#!/bin/bash
# Double-click in Finder: starts the dashboard in ASSESSMENT mode (Clipboard's assessment CRM).
cd "$(dirname "$0")" && exec /bin/bash scripts/launch.sh assessment
