/* Move with the D-pad, WASD or arrows. Press A or Space to change color.
 * Home is handled by the console at each SDL present or event pump.
 */
#include <SDL3/SDL.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static volatile sig_atomic_t quitting;

static void on_term(int sig)
{
    (void)sig;
    quitting = 1;
}

static void save_color(const char *dir, unsigned color)
{
    if (chdir(dir) != 0) return;
    FILE *out = fopen("color.tmp", "w");
    if (!out) return;
    int written = fprintf(out, "%u\n", color);
    if (fclose(out) == 0 && written > 0) {
        if (rename("color.tmp", "color") == 0) return;
    }
    SDL_Log("Could not save the selected color");
}

int main(void)
{
    if (!SDL_Init(SDL_INIT_VIDEO | SDL_INIT_GAMEPAD)) return 1;
    signal(SIGTERM, on_term);
    SDL_Window *window = NULL;
    SDL_Renderer *renderer = NULL;
    if (!SDL_CreateWindowAndRenderer("Couchmix", 960, 540, SDL_WINDOW_FULLSCREEN, &window, &renderer)) {
        SDL_Log("%s", SDL_GetError());
        SDL_Quit();
        return 1;
    }
    SDL_SetRenderVSync(renderer, 1);
    SDL_SetRenderLogicalPresentation(renderer, 320, 180, SDL_LOGICAL_PRESENTATION_LETTERBOX);
    unsigned color = 0;
    const char *save_dir = getenv("COUCHMIX_SAVE_DIR");
    char path[4096];
    int len = save_dir ? snprintf(path, sizeof(path), "%s/color", save_dir) : -1;
    FILE *saved = len >= 0 && (size_t)len < sizeof(path) ? fopen(path, "r") : NULL;
    if (saved) {
        if (fscanf(saved, "%u", &color) != 1) color = 0;
        fclose(saved);
    }
    SDL_FRect player = {150, 80, 20, 20};
    SDL_Gamepad *pad = NULL;
    while (!quitting) {
        SDL_Event event;
        while (SDL_PollEvent(&event)) {
            if (event.type == SDL_EVENT_QUIT) quitting = 1;
            if (event.type == SDL_EVENT_GAMEPAD_ADDED && !pad)
                pad = SDL_OpenGamepad(event.gdevice.which);
            if (event.type == SDL_EVENT_GAMEPAD_REMOVED && pad &&
                event.gdevice.which == SDL_GetGamepadID(pad)) {
                SDL_CloseGamepad(pad);
                pad = NULL;
            }
            if ((event.type == SDL_EVENT_GAMEPAD_BUTTON_DOWN && event.gbutton.button == SDL_GAMEPAD_BUTTON_SOUTH) ||
                (event.type == SDL_EVENT_KEY_DOWN && !event.key.repeat && event.key.key == SDLK_SPACE))
                color ^= 1;
        }
        const bool *keys = SDL_GetKeyboardState(NULL);
        int left = keys[SDL_SCANCODE_LEFT] || keys[SDL_SCANCODE_A] || (pad && SDL_GetGamepadButton(pad, SDL_GAMEPAD_BUTTON_DPAD_LEFT));
        int right = keys[SDL_SCANCODE_RIGHT] || keys[SDL_SCANCODE_D] || (pad && SDL_GetGamepadButton(pad, SDL_GAMEPAD_BUTTON_DPAD_RIGHT));
        int up = keys[SDL_SCANCODE_UP] || keys[SDL_SCANCODE_W] || (pad && SDL_GetGamepadButton(pad, SDL_GAMEPAD_BUTTON_DPAD_UP));
        int down = keys[SDL_SCANCODE_DOWN] || keys[SDL_SCANCODE_S] || (pad && SDL_GetGamepadButton(pad, SDL_GAMEPAD_BUTTON_DPAD_DOWN));
        player.x = SDL_clamp(player.x + 2 * (right - left), 0, 300);
        player.y = SDL_clamp(player.y + 2 * (down - up), 0, 160);
        SDL_SetRenderDrawColor(renderer, 19, 26, 46, 255);
        SDL_RenderClear(renderer);
        SDL_SetRenderDrawColor(renderer, color ? 245 : 79, color ? 148 : 227, color ? 65 : 207, 255);
        SDL_RenderFillRect(renderer, &player);
        SDL_RenderPresent(renderer);
    }
    if (save_dir) save_color(save_dir, color);
    if (pad) SDL_CloseGamepad(pad);
    SDL_DestroyRenderer(renderer);
    SDL_DestroyWindow(window);
    SDL_Quit();
    return 0;
}
