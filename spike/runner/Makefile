# The runner's one compiled piece: couchmix-shim.so, preloaded into games.
# Built beside runner.py, which binds it into the jail.
#
#   make -C spike/runner          (needs gcc; no other libraries)
#   make -C spike/runner test     (the shim's own test, against a stub SDL)
CFLAGS ?= -O2 -g
CFLAGS += -Wall -Wextra -Wno-unused-parameter -fPIC -fvisibility=hidden

all: couchmix-shim.so

couchmix-shim.so: shim.c
	$(CC) $(CFLAGS) -shared -o $@ $< -ldl -lpthread

tests/libSDL2-stub.so: tests/sdl_stub.c
	$(CC) $(CFLAGS) -shared -o $@ $<

tests/shim_test: tests/shim_test.c tests/libSDL2-stub.so
	$(CC) $(CFLAGS) -o $@ $< -Ltests -lSDL2-stub -Wl,-rpath,'$$ORIGIN' -lpthread

test: couchmix-shim.so tests/shim_test
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_test

clean:
	rm -f couchmix-shim.so tests/libSDL2-stub.so tests/shim_test

.PHONY: all test clean
