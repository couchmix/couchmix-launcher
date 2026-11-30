# The test carts: native programs in C, each built into a tree with its
# manifest (manifests/) and packed by dev/couchmix-pack into out/<name>.cmx.
# Built in the sim image and committed, so nothing else needs a compiler.
# From the repo:
#
#   docker run --rm -v "$PWD":/repo -w /repo/console/carts couchmix-sim make
CFLAGS ?= -O2
CFLAGS += -Wall -Wextra
LDFLAGS ?= -s
PACK = python3 ../../dev/couchmix-pack
SDL2 = $$(pkg-config --cflags --libs sdl2)
SDL3 = $$(pkg-config --cflags --libs sdl3)
GLES2 = $$(pkg-config --cflags --libs glesv2)

CARTS = probe hang crash memhog hello_gl hello_sdl3

all: $(CARTS:%=out/%.cmx)

# $(call cart,PROGRAM,LIBS): the target's cart, from the first
# prerequisite (its source) and manifests/<name>.json. Its tree is built in
# build/, packed, and removed.
define cart
	rm -rf build/$(basename $(@F)) && mkdir -p build/$(basename $(@F))/bin out
	$(CC) $(CFLAGS) -o build/$(basename $(@F))/bin/$(1) $< $(2) $(LDFLAGS)
	cp manifests/$(basename $(@F)).json build/$(basename $(@F))/manifest.json
	$(PACK) build/$(basename $(@F)) -o $@
	rm -rf build/$(basename $(@F)) && (rmdir build 2>/dev/null || true)
endef

out/probe.cmx: src/probe.c manifests/probe.json
	$(call cart,probe,$(SDL2) -lm)

out/hang.cmx: src/hang.c manifests/hang.json
	$(call cart,hang,$(SDL2))

out/crash.cmx: src/crash.c manifests/crash.json
	$(call cart,crash,$(SDL2))

out/memhog.cmx: src/memhog.c manifests/memhog.json
	$(call cart,memhog,$(SDL2))

out/hello_gl.cmx: src/hello_gl.c manifests/hello_gl.json
	$(call cart,hello_gl,$(SDL2) $(GLES2) -lm)

out/hello_sdl3.cmx: src/hello_sdl3.c manifests/hello_sdl3.json
	$(call cart,hello_sdl3,$(SDL3) -lm)

clean:
	rm -rf build

.PHONY: all clean
