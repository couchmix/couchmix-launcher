# The runner's one compiled piece: couchmix-shim.so, preloaded into games.
# Built beside runner.py, which binds it into the jail.
#
#   make -C spike/runner          (needs gcc; no other libraries)
#   make -C spike/runner test     (the shim's own tests, against stub SDL2, SDL3, and the
#                                  EGL, Wayland and OpenAL a GLFW game links)
CFLAGS ?= -O2 -g
CFLAGS += -Wall -Wextra -Wno-unused-parameter -fPIC

all: couchmix-shim.so

couchmix-shim.so: shim.c
	$(CC) $(CFLAGS) -fvisibility=hidden -shared -o $@ $< -ldl -lpthread

tests/libSDL2-stub.so: tests/sdl_stub.c
	$(CC) $(CFLAGS) -shared -o $@ $<

tests/shim_test: tests/shim_test.c tests/libSDL2-stub.so
	$(CC) $(CFLAGS) -o $@ $< -Ltests -lSDL2-stub -Wl,-rpath,'$$ORIGIN' -lpthread -ldl

tests/libSDL3-stub.so: tests/sdl3_stub.c
	$(CC) $(CFLAGS) -shared -o $@ $<

tests/shim3_test: tests/shim3_test.c tests/libSDL3-stub.so
	$(CC) $(CFLAGS) -o $@ $< -Ltests -lSDL3-stub -Wl,-rpath,'$$ORIGIN' -lpthread

tests/libnative-stub.so: tests/native_stub.c
	$(CC) $(CFLAGS) -shared -o $@ $<

tests/shim_native_test: tests/shim_native_test.c tests/libnative-stub.so
	$(CC) $(CFLAGS) -o $@ $< -Ltests -lnative-stub -Wl,-rpath,'$$ORIGIN' -lpthread -ldl

test: couchmix-shim.so tests/shim_test tests/shim3_test tests/shim_native_test
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_test
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim3_test
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_native_test

# The walls cart (tests/test_runner.py, Walls): needs libsdl2-dev.
tests/walls/bin/walls: tests/walls.c
	mkdir -p tests/walls/bin
	$(CC) $(CFLAGS) -o $@ $< $$(pkg-config --cflags --libs sdl2)
	printf '{"couchmix": 1, "name": "Walls", "exec": ["bin/walls"]}\n' > tests/walls/manifest.json

walls: tests/walls/bin/walls

clean:
	rm -rf couchmix-shim.so tests/libSDL2-stub.so tests/shim_test tests/libSDL3-stub.so tests/shim3_test \
	  tests/libnative-stub.so tests/shim_native_test tests/walls

.PHONY: all test walls clean
