# The runner's one compiled piece: couchmix-shim.so, preloaded into games.
# Built beside runner.py, which binds it into the jail.
#
#   make -C spike/runner          (needs gcc; no other libraries)
#   make -C spike/runner test     (the shim's own tests, against stub SDL2, SDL3, and the
#                                  EGL, Wayland and OpenAL a GLFW game links, linked
#                                  or dlopen()ed; its pause notice; and the scale it hides)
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

tests/shim_notice_test: tests/shim_notice_test.c tests/libnative-stub.so
	$(CC) $(CFLAGS) -o $@ $< -Ltests -lnative-stub -Wl,-rpath,'$$ORIGIN' -lpthread -ldl

tests/shim_scale_test: tests/shim_scale_test.c tests/libnative-stub.so
	$(CC) $(CFLAGS) -o $@ $< -Ltests -lnative-stub -Wl,-rpath,'$$ORIGIN' -ldl

# The same stub under the sonames of what a game dlopen()s, RTLD_LOCAL.
LOCAL_LIBS = tests/local/libwayland-client.so.0 tests/local/libopenal.so.1 tests/local/libopenal.so.0

tests/local/%: tests/native_stub.c
	mkdir -p tests/local
	$(CC) $(CFLAGS) -shared -Wl,-soname,$* -o $@ $<

tests/shim_local_test: tests/shim_local_test.c
	$(CC) $(CFLAGS) -o $@ $< -lpthread -ldl

test: couchmix-shim.so tests/shim_test tests/shim3_test tests/shim_native_test tests/shim_notice_test \
      tests/shim_scale_test tests/shim_local_test $(LOCAL_LIBS)
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_test
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_test quit-playing
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim3_test
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim3_test quit-playing
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_native_test
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_native_test quit-playing
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_notice_test
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_scale_test
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_scale_test native
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_local_test tests/local libopenal.so.1
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_local_test tests/local libopenal.so.0

# The walls cart (tests/test_runner.py, Walls): needs libsdl2-dev.
tests/walls/bin/walls: tests/walls.c
	mkdir -p tests/walls/bin
	$(CC) $(CFLAGS) -o $@ $< $$(pkg-config --cflags --libs sdl2)
	printf '{"couchmix": 1, "name": "Walls", "exec": ["bin/walls"]}\n' > tests/walls/manifest.json

walls: tests/walls/bin/walls

# The toplevel cart (tests/test_runner.py, Toplevel): a window made as GLFW
# makes one. Needs libegl-dev, for the present library the runner wants.
tests/toplevel/bin/toplevel: tests/toplevel.c
	mkdir -p tests/toplevel/bin
	$(CC) $(CFLAGS) -o $@ $< -ldl -Wl,--no-as-needed -lEGL
	printf '{"couchmix": 1, "name": "Toplevel", "exec": ["bin/toplevel"]}\n' > tests/toplevel/manifest.json

toplevel: tests/toplevel/bin/toplevel

# The density cart (tests/test_runner.py, Density): an SDL2 game that asks
# for a high-density window. Needs libsdl2-dev.
tests/density/bin/density: tests/density.c
	mkdir -p tests/density/bin
	$(CC) $(CFLAGS) -o $@ $< $$(pkg-config --cflags --libs sdl2)
	printf '{"couchmix": 1, "name": "Density", "exec": ["bin/density"]}\n' > tests/density/manifest.json

density: tests/density/bin/density

clean:
	rm -rf couchmix-shim.so tests/libSDL2-stub.so tests/shim_test tests/libSDL3-stub.so tests/shim3_test \
	  tests/libnative-stub.so tests/shim_native_test tests/shim_notice_test tests/shim_scale_test tests/local \
	  tests/shim_local_test tests/walls tests/toplevel tests/density

.PHONY: all test walls toplevel density clean
