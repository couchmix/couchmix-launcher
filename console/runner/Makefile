# Native components of the game runner. Only the audio fader needs PipeWire headers.
CFLAGS ?= -O2 -g
CFLAGS += -Wall -Wextra -Wno-unused-parameter -fPIC

all: couchmix-shim.so couchmix-wlproxy couchmix-audio-fader

couchmix-audio-fader: audio_fader.c
	$(CC) $(CFLAGS) -I/usr/include/pipewire-0.3 -I/usr/include/spa-0.2 -o $@ $< -lpipewire-0.3

couchmix-wlproxy: wlproxy.c
	$(CC) $(CFLAGS) -o $@ $<

tests/wlproxy_test: tests/wlproxy_test.c
	$(CC) $(CFLAGS) -o $@ $<

test-proxy: couchmix-wlproxy tests/wlproxy_test
	tests/wlproxy_test ./couchmix-wlproxy


couchmix-shim.so: shim.c
	$(CC) $(CFLAGS) -fvisibility=hidden -shared -o $@ shim.c -ldl -lpthread

tests/shim_vram_portable: shim.c tests/shim_vram_test.c
	$(CC) $(CFLAGS) -DCOUCHMIX_VRAM_PORTABLE_TEST -DSHIM_VRAM_PORTABLE_MAIN -o $@ $^

test: test-proxy couchmix-shim.so tests/shim_vram_portable
	tests/shim_vram_portable

# The walls fixture (tests/test_runner.py, Walls): needs libsdl2-dev.
tests/walls/bin/walls: tests/walls.c
	mkdir -p tests/walls/bin
	$(CC) $(CFLAGS) -o $@ $< $$(pkg-config --cflags --libs sdl2)

walls: tests/walls/bin/walls

# The toplevel fixture (tests/test_runner.py, Toplevel): a window made as GLFW
# makes one. Needs libegl-dev for its presentation calls.
tests/toplevel/bin/toplevel: tests/toplevel.c
	mkdir -p tests/toplevel/bin
	$(CC) $(CFLAGS) -o $@ $< -ldl -Wl,--no-as-needed -lEGL

toplevel: tests/toplevel/bin/toplevel

# The density fixture (tests/test_runner.py, Density): an SDL2 game that asks
# for a high-density window. Needs libsdl2-dev.
tests/density/bin/density: tests/density.c
	mkdir -p tests/density/bin
	$(CC) $(CFLAGS) -o $@ $< $$(pkg-config --cflags --libs sdl2)

density: tests/density/bin/density

clean:
	rm -rf couchmix-wlproxy tests/wlproxy_test couchmix-shim.so couchmix-audio-fader \
	  tests/shim_vram_portable tests/walls tests/toplevel tests/density

.PHONY: all test test-proxy walls toplevel density clean
