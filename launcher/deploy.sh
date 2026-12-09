#!/bin/sh
# Deploy the launcher to a developer-enabled Couchmix A/B image.
exec "$(dirname "$0")/../console/pi/deploy-component.sh" launcher "$@"
