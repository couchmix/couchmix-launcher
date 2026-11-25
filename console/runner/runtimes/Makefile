# Console-owned built-in runtime adapters (docs/MILESTONE_022.md).
# Linked dynamically (and with 16 KiB PT_LOAD page alignment on aarch64 for Pi 5
# + Radxa ROCK 5C) so couchmix-shim.so works unmodified.

CC ?= gcc
ARCH := $(shell uname -m)
CFLAGS ?= -O2 -g
CFLAGS += -Wall -Wextra -Wno-unused-parameter
LDFLAGS_ALIGN :=
ifeq ($(filter aarch64 arm64,$(ARCH)),$(ARCH))
LDFLAGS_ALIGN := -Wl,-z,max-page-size=16384
endif

SDL2_CFLAGS := $(shell pkg-config --cflags sdl2 2>/dev/null)
SDL2_LIBS := $(shell pkg-config --libs sdl2 2>/dev/null)
GLES2_CFLAGS := $(shell pkg-config --cflags glesv2 2>/dev/null)
GLES2_LIBS := $(shell pkg-config --libs glesv2 2>/dev/null)
WPE_CFLAGS := $(shell pkg-config --cflags wpe-webkit-2.0 wpebackend-fdo-1.0 egl glesv2 wayland-server 2>/dev/null)
WPE_LIBS := $(shell pkg-config --libs wpe-webkit-2.0 wpebackend-fdo-1.0 egl glesv2 wayland-server 2>/dev/null)

ifeq ($(REQUIRE_FULL),1)
ifeq ($(strip $(SDL2_LIBS)),)
$(error REQUIRE_FULL=1: missing pkg-config sdl2 (install libsdl2-dev))
endif
ifeq ($(strip $(WPE_LIBS)),)
$(error REQUIRE_FULL=1: missing pkg-config wpe-webkit-2.0 wpebackend-fdo-1.0 egl glesv2 wayland-server)
endif
endif

all: couchmix-tic80 couchmix-love couchmix-web couchmix-moonlight couchmix-godot couchmix-ruffle couchmix-portmaster couchmix-chiaki couchmix-cloud $(if $(SDL2_LIBS),couchmix-libretro,)

couchmix-libretro: couchmix_libretro.c libretro_abi.h
	$(CC) $(CFLAGS) $(SDL2_CFLAGS) $(if $(GLES2_LIBS),-DHAVE_GLES2 $(GLES2_CFLAGS),) $(LDFLAGS_ALIGN) -o $@ $< $(SDL2_LIBS) $(if $(GLES2_LIBS),$(GLES2_LIBS),) -ldl -lm

couchmix-tic80: couchmix_tic80.c
	$(CC) $(CFLAGS) $(LDFLAGS_ALIGN) -o $@ $<

couchmix-love: couchmix_love.c
	$(CC) $(CFLAGS) $(LDFLAGS_ALIGN) -o $@ $<

couchmix-web: couchmix_web.c
	$(CC) $(CFLAGS) $(if $(and $(SDL2_LIBS),$(WPE_LIBS)),-DHAVE_WPE_WEBKIT $(SDL2_CFLAGS) $(WPE_CFLAGS),) $(LDFLAGS_ALIGN) -o $@ $< $(if $(and $(SDL2_LIBS),$(WPE_LIBS)),$(SDL2_LIBS) $(WPE_LIBS),) -lpthread

couchmix-moonlight: couchmix_moonlight.c
	$(CC) $(CFLAGS) $(LDFLAGS_ALIGN) -o $@ $<

couchmix-godot: couchmix_godot.c
	$(CC) $(CFLAGS) $(LDFLAGS_ALIGN) -o $@ $<

couchmix-ruffle: couchmix_ruffle.c
	$(CC) $(CFLAGS) $(LDFLAGS_ALIGN) -o $@ $<

couchmix-portmaster: couchmix_portmaster.c
	$(CC) $(CFLAGS) $(LDFLAGS_ALIGN) -o $@ $<

couchmix-chiaki: couchmix_chiaki.c
	$(CC) $(CFLAGS) $(LDFLAGS_ALIGN) -o $@ $<

couchmix-cloud: couchmix_cloud.c
	$(CC) $(CFLAGS) $(LDFLAGS_ALIGN) -o $@ $<

install: all
	install -d $(DESTDIR)/usr/lib/couchmix/runtimes
	install -d $(DESTDIR)/usr/lib/couchmix/runtimes/portmaster
	install -m 755 couchmix-tic80 $(DESTDIR)/usr/lib/couchmix/runtimes/couchmix-tic80
	install -m 755 couchmix-love $(DESTDIR)/usr/lib/couchmix/runtimes/couchmix-love
	install -m 755 couchmix-web $(DESTDIR)/usr/lib/couchmix/runtimes/couchmix-web
	install -m 755 couchmix-moonlight $(DESTDIR)/usr/lib/couchmix/runtimes/couchmix-moonlight
	install -m 755 couchmix-godot $(DESTDIR)/usr/lib/couchmix/runtimes/couchmix-godot
	install -m 755 couchmix-ruffle $(DESTDIR)/usr/lib/couchmix/runtimes/couchmix-ruffle
	install -m 755 couchmix-portmaster $(DESTDIR)/usr/lib/couchmix/runtimes/couchmix-portmaster
	install -m 755 couchmix-chiaki $(DESTDIR)/usr/lib/couchmix/runtimes/couchmix-chiaki
	install -m 755 couchmix-cloud $(DESTDIR)/usr/lib/couchmix/runtimes/couchmix-cloud
	if [ -f couchmix-libretro ]; then \
	  install -m 755 couchmix-libretro $(DESTDIR)/usr/lib/couchmix/runtimes/couchmix-libretro; \
	fi
	if [ -d portmaster ]; then \
	  install -m 644 portmaster/control.txt $(DESTDIR)/usr/lib/couchmix/runtimes/portmaster/control.txt; \
	  install -m 644 portmaster/mod_couchmix.txt $(DESTDIR)/usr/lib/couchmix/runtimes/portmaster/mod_couchmix.txt; \
	  install -m 755 portmaster/pm_platform_helper $(DESTDIR)/usr/lib/couchmix/runtimes/portmaster/pm_platform_helper; \
	  install -m 755 portmaster/gptokeyb $(DESTDIR)/usr/lib/couchmix/runtimes/portmaster/gptokeyb; \
	fi

clean:
	rm -f couchmix-libretro couchmix-tic80 couchmix-love couchmix-web couchmix-moonlight couchmix-godot couchmix-ruffle couchmix-portmaster couchmix-chiaki couchmix-cloud

.PHONY: all install clean
