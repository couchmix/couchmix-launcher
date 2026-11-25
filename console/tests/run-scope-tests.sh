#!/bin/sh
# Run the supervisor tests that need real systemd scopes (memory and task
# limits) in the systemd sim: systemd as PID 1 and the couch user's manager, as
# on the Pi; and test_boot, setup.sh's boot changes. From console/:
#
#   tests/run-scope-tests.sh                                 memory/task limits and test_boot
#   tests/run-scope-tests.sh test_library_supervisor.TasksMax.test_one_that_aborts_at_once
#
# The image is $COUCHMIX_SD_IMAGE (couchmix-sim-systemd by default; milestone
# 021's branch tags it couchmix-sim-systemd:m021); the container is
# m11-scope-tests-<pid>, removed after. It's privileged, so TasksMaxJail's
# bwrap can make its namespaces.
set -eu
cd "$(dirname "$0")/.."
[ $# -eq 0 ] && set -- test_library_supervisor.MemoryMax test_library_supervisor.TasksCount test_library_supervisor.TasksMax \
  test_library_supervisor.TasksMaxJail test_boot
NAME="${COUCHMIX_TEST_CONTAINER:-m11-scope-tests}-$$"
docker run -d --name "$NAME" --privileged --cgroupns=private --memory=2g \
  -v "$PWD":/console:ro "${COUCHMIX_SD_IMAGE:-couchmix-sim-systemd}" > /dev/null
trap 'docker rm -f "$NAME" > /dev/null' EXIT
UID_=$(docker exec "$NAME" id -u couch)
for _ in $(seq 1 100); do
  docker exec "$NAME" test -S /run/user/$UID_/bus && break
  sleep 0.2
done
docker exec "$NAME" sh -ec 'cp -R /console /tmp/test-console && chown -R couch /tmp/test-console'
docker exec -u couch "$NAME" make -Bs -C /tmp/test-console/tests/fixtures runtimes
docker exec -w /tmp/test-console/tests "$NAME" runuser -u couch -- env HOME=/home/couch PYTHONDONTWRITEBYTECODE=1 \
  XDG_RUNTIME_DIR=/run/user/$UID_ DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$UID_/bus \
  COUCHMIX_RUNTIMES_DIR=/tmp/test-console/tests/fixtures/runtimes COUCHMIX_TEST_SCOPE=1 COUCHMIX_TEST_VERBOSE="${COUCHMIX_TEST_VERBOSE:-}" \
  python3 -m unittest -v "$@"
