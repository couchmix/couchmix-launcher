#!/bin/sh
# Deploy couchmix-system to a developer-enabled Couchmix A/B image.
exec "$(dirname "$0")/../console/pi/deploy-component.sh" system "$@"
