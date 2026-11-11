# benchcart.cmx: built in the sim image and committed, so the bench needs
# no compiler on the console. From the repo:
#   docker run --rm -v "$PWD":/repo -w /repo/console/bench/benchcart couchmix-sim:m021 make
CFLAGS ?= -O2 -g
benchcart.cmx: benchcart.c
	rm -rf tree && mkdir -p tree/bin
	$(CC) $(CFLAGS) -Wall -Wextra -o tree/bin/benchcart benchcart.c $$(pkg-config --cflags --libs sdl2)
	printf '{"couchmix": 1, "name": "Bench", "version": "1.0", "exec": ["bin/benchcart"]}\n' > tree/manifest.json
	python3 ../../../dev/couchmix-pack tree -o $@
	rm -rf tree
