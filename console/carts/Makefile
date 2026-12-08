# Build test-only projects on ARM64 Linux with the console's SDL/GLES headers.
CFLAGS ?= -O2
CFLAGS += -Wall -Wextra
LDFLAGS += -Wl,-z,max-page-size=16384
OUT ?= out
GAMES := probe hello-gl hello-sdl3

.PHONY: all $(GAMES)
all: $(GAMES)
$(GAMES): %: $(OUT)/%/bin/game $(OUT)/%/couchmix.json

$(OUT)/probe/bin/game: LIBS = sdl2
$(OUT)/hello-gl/bin/game: LIBS = sdl2 glesv2
$(OUT)/hello-sdl3/bin/game: LIBS = sdl3

$(OUT)/%/bin/game: %/main.c
	@mkdir -p $(@D)
	$(CC) $(CPPFLAGS) $(CFLAGS) -o $@ $< $$(pkg-config --cflags --libs $(LIBS)) $(LDFLAGS) -lm

$(OUT)/%/couchmix.json: %/couchmix.json
	@mkdir -p $(@D)
	cp $< $@
