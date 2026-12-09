# Sourced by the image verification scripts after reading the image name.
case "$NAME" in
  couchmix-launcher-x86_64-*) IMAGE_PLATFORM=linux/amd64 ;;
  *) IMAGE_PLATFORM=linux/arm64 ;;
esac
export IMAGE_PLATFORM
BUILDER="couchmix-image-builder:${IMAGE_PLATFORM#linux/}"
export BUILDER
