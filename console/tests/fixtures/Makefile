# The real console adapter dispatches the test PCK to this fake export template.
.PHONY: runtimes
runtimes: runtimes/couchmix-godot runtimes/bin/godot4-template

runtimes/couchmix-godot: ../../runner/runtimes/couchmix_godot.c
	mkdir -p runtimes
	$(CC) $(CFLAGS) -Wall -Wextra -O2 -o $@ $<

runtimes/bin/godot4-template: godot_stub.c
	mkdir -p runtimes/bin
	$(CC) $(CFLAGS) -Wall -Wextra -O2 -o $@ $< $$(pkg-config --cflags --libs sdl2)
