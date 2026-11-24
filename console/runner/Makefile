# The runner's one compiled piece: couchmix-shim.so, preloaded into games.
# Built beside runner.py, which binds it into the jail.
#
#   make -C console/runner          (needs gcc; no other libraries)
#   make -C console/runner test     (the shim's own tests, against stub SDL2, SDL3, and the
#                                  EGL, Wayland and OpenAL a GLFW game links, linked
#                                  or dlopen()ed; PulseAudio, idle checkpoints,
#                                  the pause clock, Vulkan resolver dispatch,
#                                  its pause notice, and the scale it hides)
CFLAGS ?= -O2 -g
CFLAGS += -Wall -Wextra -Wno-unused-parameter -fPIC

all: couchmix-shim.so

couchmix-shim.so: shim.c shim_pulse.c shim_pulse.h
	$(CC) $(CFLAGS) -fvisibility=hidden -shared -o $@ shim.c shim_pulse.c -ldl -lpthread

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

tests/shim_idle_test: tests/shim_idle_test.c tests/libnative-stub.so
	$(CC) $(CFLAGS) -o $@ $< -lpthread -ldl

tests/libpulse-stub.so: tests/pulse_stub.c
	$(CC) $(CFLAGS) -shared -o $@ $< -lpthread

tests/shim_pulse_test: tests/shim_pulse_test.c shim_pulse.c shim_pulse.h tests/libpulse-stub.so
	$(CC) $(CFLAGS) -DCOUCHMIX_PULSE_TEST -o $@ tests/shim_pulse_test.c shim_pulse.c -Ltests -lpulse-stub -Wl,-rpath,'$$ORIGIN' -lpthread -ldl

tests/shim_live_stream_test: tests/shim_live_stream_test.c tests/libSDL2-stub.so tests/libpulse-stub.so
	$(CC) $(CFLAGS) -o $@ $< -Ltests -lSDL2-stub -lpulse-stub -Wl,-rpath,'$$ORIGIN' -lpthread -ldl

tests/shim_scale_test: tests/shim_scale_test.c tests/libnative-stub.so
	$(CC) $(CFLAGS) -o $@ $< -Ltests -lnative-stub -Wl,-rpath,'$$ORIGIN' -ldl

tests/vulkan/libvulkan.so.1: tests/vulkan_stub.c tests/vulkan_fixture.h
	mkdir -p tests/vulkan
	$(CC) $(CFLAGS) -shared -Wl,-soname,libvulkan.so.1 -Wl,-Bsymbolic-functions -o $@ $<

tests/vulkan/layer.so: tests/vulkan_layer_stub.c tests/vulkan_fixture.h
	mkdir -p tests/vulkan
	$(CC) $(CFLAGS) -shared -Wl,-Bsymbolic-functions -o $@ $<

tests/shim_vulkan_test: tests/shim_vulkan_test.c tests/vulkan_fixture.h
	$(CC) $(CFLAGS) -o $@ $< -ldl -lpthread

tests/shim_vulkan_direct_test: tests/shim_vulkan_test.c tests/vulkan_fixture.h tests/vulkan/libvulkan.so.1
	$(CC) $(CFLAGS) -DVULKAN_TEST_DIRECT -o $@ $< -Ltests/vulkan -l:libvulkan.so.1 -Wl,-rpath,'$$ORIGIN/vulkan' -ldl -lpthread

# The same stub under the sonames of what a game dlopen()s, RTLD_LOCAL.
LOCAL_LIBS = tests/local/libwayland-client.so.0 tests/local/libopenal.so.1 tests/local/libopenal.so.0 \
             tests/local/libSDL2-2.0.so.0 tests/local/libSDL3.so.0

tests/local/libSDL2-2.0.so.0: tests/sdl_stub.c
	mkdir -p tests/local
	$(CC) $(CFLAGS) -shared -Wl,-soname,libSDL2-2.0.so.0 -o $@ $<

tests/local/libSDL3.so.0: tests/sdl3_stub.c
	mkdir -p tests/local
	$(CC) $(CFLAGS) -shared -Wl,-soname,libSDL3.so.0 -o $@ $<

tests/local/%: tests/native_stub.c
	mkdir -p tests/local
	$(CC) $(CFLAGS) -shared -Wl,-soname,$* -o $@ $<

tests/shim_local_test: tests/shim_local_test.c
	$(CC) $(CFLAGS) -o $@ $< -lpthread -ldl

tests/shadercache/libegl-gl-stub.so: tests/shim_shader_cache_test.c
	mkdir -p tests/shadercache
	$(CC) $(CFLAGS) -DSHIM_SC_STUB_EGL_GL -shared -Wl,-Bsymbolic-functions -o $@ $< -ldl

tests/shadercache/libvulkan.so.1: tests/shim_shader_cache_test.c
	mkdir -p tests/shadercache
	$(CC) $(CFLAGS) -DSHIM_SC_STUB_VK_LOADER -shared -Wl,-soname,libvulkan.so.1 -Wl,-Bsymbolic-functions -o $@ $<

tests/shadercache/layer.so: tests/shim_shader_cache_test.c
	mkdir -p tests/shadercache
	$(CC) $(CFLAGS) -DSHIM_SC_STUB_VK_LAYER -shared -Wl,-Bsymbolic-functions -o $@ $<

tests/shim_shader_cache_test: tests/shim_shader_cache_test.c
	$(CC) $(CFLAGS) -o $@ $< -ldl

tests/shim_shader_cache_direct_test: tests/shim_shader_cache_test.c tests/shadercache/libegl-gl-stub.so tests/shadercache/libvulkan.so.1
	$(CC) $(CFLAGS) -DSHIM_SC_TEST_DIRECT -o $@ $< -Ltests/shadercache -l:libegl-gl-stub.so -l:libvulkan.so.1 -Wl,-rpath,'$$ORIGIN/shadercache' -ldl

test: couchmix-shim.so tests/shim_test tests/shim3_test tests/shim_native_test tests/shim_notice_test \
      tests/shim_scale_test tests/shim_local_test tests/shim_idle_test tests/shim_pulse_test \
      tests/shim_live_stream_test tests/shim_vulkan_test tests/shim_vulkan_direct_test tests/vulkan/layer.so $(LOCAL_LIBS) \
      tests/shim_shader_cache_test tests/shim_shader_cache_direct_test \
      tests/shadercache/libegl-gl-stub.so tests/shadercache/libvulkan.so.1 tests/shadercache/layer.so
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
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_idle_test tests/libnative-stub.so
	tests/shim_pulse_test tests/libpulse-stub.so
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_live_stream_test
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_live_stream_test quit-playing
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_vulkan_test tests/vulkan/libvulkan.so.1 tests/vulkan/layer.so
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_vulkan_direct_test tests/vulkan/libvulkan.so.1 tests/vulkan/layer.so
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_vulkan_test tests/vulkan/libvulkan.so.1 tests/vulkan/layer.so inactive
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_vulkan_direct_test tests/vulkan/libvulkan.so.1 tests/vulkan/layer.so inactive
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_shader_cache_test tests/shadercache/libegl-gl-stub.so tests/shadercache/libvulkan.so.1 tests/shadercache/layer.so active
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_shader_cache_test tests/shadercache/libegl-gl-stub.so tests/shadercache/libvulkan.so.1 tests/shadercache/layer.so inactive
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_shader_cache_direct_test tests/shadercache/libegl-gl-stub.so tests/shadercache/libvulkan.so.1 tests/shadercache/layer.so active
	LD_PRELOAD=$(CURDIR)/couchmix-shim.so tests/shim_shader_cache_direct_test tests/shadercache/libegl-gl-stub.so tests/shadercache/libvulkan.so.1 tests/shadercache/layer.so inactive

# The walls cart (tests/test_runner.py, Walls): needs libsdl2-dev.
tests/walls/bin/walls: tests/walls.c
	mkdir -p tests/walls/bin
	$(CC) $(CFLAGS) -o $@ $< $$(pkg-config --cflags --libs sdl2)
	printf '{"couchmix": 1, "name": "Walls", "exec": ["bin/walls"]}\n' > tests/walls/manifest.json

walls: tests/walls/bin/walls

# The toplevel cart (tests/test_runner.py, Toplevel): a window made as GLFW
# makes one. Needs libegl-dev for its presentation calls.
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
	  tests/shim_idle_test tests/libpulse-stub.so tests/shim_pulse_test tests/shim_live_stream_test \
	  tests/shim_vulkan_test tests/shim_vulkan_direct_test tests/vulkan \
	  tests/shim_shader_cache_test tests/shim_shader_cache_direct_test tests/shadercache \
	  tests/shim_local_test tests/walls tests/toplevel tests/density

.PHONY: all test walls toplevel density clean
