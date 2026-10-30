/* static: a statically linked program, which a cart's can't be. The
 * console sees a game's frames through the libraries it links (the shim
 * hooks their present calls), so the validator refuses this one
 * (static_binary), and so does couchmix-pack: the Makefile packs it with
 * --no-check-program. */
#include <stdio.h>

int main(void)
{
    puts("static: linked statically, so no console should run it");
    return 0;
}
