#!/bin/sh
# Run the library tests in the couchmix-sim container: URL identity, the
# validator, the fetch worker against the fault server, the store's writer
# thread, the supervisor's library protocol and games (with the real jail
# too), crash injection, and LAN Drop. From console/:
#
#   tests/run-library-tests.sh                           all of them
#   tests/run-library-tests.sh test_library_fetch.Cancel one class
#   CRASH_LOOPS=500 tests/run-library-tests.sh test_library_crash
#
# The container is named m3lib-tests-<pid>, or $COUCHMIX_TEST_CONTAINER-<pid>,
# from the image $COUCHMIX_SIM_IMAGE (default couchmix-sim).
#
# The container gets no network but loopback (so "offline" is real), a fake
# DNS server on 127.0.0.1 (host_not_found, a lookup that hangs), and a small
# tmpfs (a disk that fills up). Root only writes resolv.conf and starts the
# DNS server, which needs port 53; the tests run as the unprivileged couch
# user. Nothing from /dev is mounted. Docker's seccomp and AppArmor profiles
# and its masked /proc are off, so bwrap can make a game's jail (user
# namespaces and a /proc of its own) for the supervisor's RealJail cases.
set -e
cd "$(dirname "$0")/.."
[ $# -eq 0 ] && set -- test_library_urls test_library_validator test_library_fetch \
  test_library_store test_library_supervisor test_dev_install test_dev_install_files \
  test_dev_install_retirement test_dev_preparation test_library_crash test_lan_drop
exec docker run --rm --init --name "${COUCHMIX_TEST_CONTAINER:-m3lib-tests}-$$" --network none -u root \
  --security-opt seccomp=unconfined --security-opt apparmor=unconfined --security-opt systempaths=unconfined \
  --tmpfs /small:rw,size=16m,mode=1777 --memory=2g \
  -v "$PWD/..":/repo:ro \
  -e CRASH_LOOPS -e CRASH_WORKER_LOOPS -e CRASH_SUPERVISOR_LOOPS -e CRASH_GAME_LOOPS \
  -e CRASH_SEED -e COUCHMIX_TEST_VERBOSE \
  "${COUCHMIX_SIM_IMAGE:-couchmix-sim}" sh -ec '
    printf "nameserver 127.0.0.1\noptions timeout:30 attempts:1\n" > /etc/resolv.conf
    mkdir -p /tmp/cmx-tests
    cp -R /repo/console /tmp/cmx-tests/
    ln -s /repo/dev /tmp/cmx-tests/dev
    chown -R couch /tmp/cmx-tests/console
    export COUCHMIX_RUNTIMES_DIR=/tmp/cmx-tests/console/tests/fixtures/runtimes
    runuser -u couch -- make -Bs -C /tmp/cmx-tests/console/tests/fixtures runtimes
    python3 -B /tmp/cmx-tests/console/tests/fault_server.py dns > /tmp/dns.log 2>&1 &
    for _ in $(seq 1 50); do grep -q "fake dns" /tmp/dns.log 2>/dev/null && break; sleep 0.1; done
    cd /tmp/cmx-tests/console/tests
    exec runuser -u couch -- env HOME=/home/couch PYTHONDONTWRITEBYTECODE=1 \
      COUCHMIX_TEST_DNS=1 COUCHMIX_TEST_NONET=1 COUCHMIX_TEST_SMALLFS=/small \
      CRASH_LOOPS="$CRASH_LOOPS" CRASH_WORKER_LOOPS="$CRASH_WORKER_LOOPS" \
      CRASH_SUPERVISOR_LOOPS="$CRASH_SUPERVISOR_LOOPS" CRASH_GAME_LOOPS="$CRASH_GAME_LOOPS" \
      CRASH_SEED="$CRASH_SEED" COUCHMIX_TEST_VERBOSE="$COUCHMIX_TEST_VERBOSE" \
      python3 -m unittest -v "$@"
  ' sh "$@"
