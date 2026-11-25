# Console-owned Godot adapter.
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

all: couchmix-godot

couchmix-godot: couchmix_godot.c
	$(CC) $(CFLAGS) $(LDFLAGS_ALIGN) -o $@ $<

install: all
	install -d "$(DESTDIR)/usr/lib/couchmix/runtimes/bin"
	install -m 755 couchmix-godot "$(DESTDIR)/usr/lib/couchmix/runtimes/"

clean:
	rm -f couchmix-godot

.PHONY: all install clean
