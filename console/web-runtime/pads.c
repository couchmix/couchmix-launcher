/* The jail exposes a clone for each occupied player slot as /dev/input/eventN.
 * SDL's device indexes change on hotplug. Use the path for the player number,
 * and the instance ID to reject late rumble commands for a replaced pad. */
#include <SDL2/SDL.h>
#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>

#define SLOTS 4

struct pad {
    SDL_GameController *gc;
    SDL_JoystickID id;
    int changed;
};

static struct pad pads[SLOTS];

static int player(const char *path)
{
    static const char prefix[] = "/dev/input/event";
    if (!path || strncmp(path, prefix, sizeof(prefix) - 1))
        return -1;
    const char *n = path + sizeof(prefix) - 1;
    return n[0] >= '0' && n[0] < '0' + SLOTS && !n[1] ? n[0] - '0' : -1;
}

static void remove_pad(int slot)
{
    SDL_GameControllerClose(pads[slot].gc);
    pads[slot] = (struct pad){0};
    printf("[%d]\n", slot);
}

static void add_pad(int slot, int index)
{
    if (slot < 0)
        return;
    SDL_GameController *gc = SDL_GameControllerOpen(index);
    if (!gc) {
        fprintf(stderr, "pads: P%d: %s\n", slot + 1, SDL_GetError());
        return;
    }
    SDL_JoystickID id = SDL_JoystickInstanceID(SDL_GameControllerGetJoystick(gc));
    if (pads[slot].gc) {
        if (pads[slot].id == id) {
            SDL_GameControllerClose(gc);
            return;
        }
        remove_pad(slot);
    }
    pads[slot] = (struct pad){gc, id, 1};
}

static void update(void)
{
    SDL_Event ev;
    while (SDL_PollEvent(&ev)) {
        if (ev.type == SDL_CONTROLLERDEVICEADDED) {
            int index = ev.cdevice.which;
            add_pad(player(SDL_GameControllerPathForIndex(index)), index);
        } else if (ev.type == SDL_CONTROLLERDEVICEREMOVED) {
            for (int i = 0; i < SLOTS; ++i)
                if (pads[i].gc && pads[i].id == ev.cdevice.which)
                    remove_pad(i);
        } else if (ev.type == SDL_CONTROLLERAXISMOTION ||
                   ev.type == SDL_CONTROLLERBUTTONDOWN || ev.type == SDL_CONTROLLERBUTTONUP) {
            SDL_JoystickID id = ev.type == SDL_CONTROLLERAXISMOTION ? ev.caxis.which : ev.cbutton.which;
            for (int i = 0; i < SLOTS; ++i)
                if (pads[i].gc && pads[i].id == id)
                    pads[i].changed = 1;
        }
    }

    /* W3C standard mapping. Triggers occupy 6 and 7, Home is reserved. */
    static const SDL_GameControllerButton buttons[] = {
        SDL_CONTROLLER_BUTTON_A, SDL_CONTROLLER_BUTTON_B,
        SDL_CONTROLLER_BUTTON_X, SDL_CONTROLLER_BUTTON_Y,
        SDL_CONTROLLER_BUTTON_LEFTSHOULDER, SDL_CONTROLLER_BUTTON_RIGHTSHOULDER,
        SDL_CONTROLLER_BUTTON_INVALID, SDL_CONTROLLER_BUTTON_INVALID,
        SDL_CONTROLLER_BUTTON_BACK, SDL_CONTROLLER_BUTTON_START,
        SDL_CONTROLLER_BUTTON_LEFTSTICK, SDL_CONTROLLER_BUTTON_RIGHTSTICK,
        SDL_CONTROLLER_BUTTON_DPAD_UP, SDL_CONTROLLER_BUTTON_DPAD_DOWN,
        SDL_CONTROLLER_BUTTON_DPAD_LEFT, SDL_CONTROLLER_BUTTON_DPAD_RIGHT,
    };
    for (int i = 0; i < SLOTS; ++i) {
        struct pad *p = &pads[i];
        if (!p->changed)
            continue;
        p->changed = 0;
        unsigned mask = 0;
        for (unsigned j = 0; j < SDL_arraysize(buttons); ++j)
            if (buttons[j] != SDL_CONTROLLER_BUTTON_INVALID && SDL_GameControllerGetButton(p->gc, buttons[j]))
                mask |= 1u << j;
        /* One JSON line per changed pad. A line with just the slot removes it. */
        printf("[%d,%d,%d,%u", i, p->id, SDL_GameControllerHasRumble(p->gc), mask);
        for (int j = SDL_CONTROLLER_AXIS_LEFTX; j <= SDL_CONTROLLER_AXIS_TRIGGERRIGHT; ++j)
            printf(",%d", SDL_GameControllerGetAxis(p->gc, j));
        puts("]");
    }
}

static void rumble(const char *line)
{
    unsigned slot, low, high, ms;
    int id;
    if (sscanf(line, "%u %d %u %u %u", &slot, &id, &low, &high, &ms) != 5 ||
        slot >= SLOTS || low > 65535 || high > 65535 || ms > 5000)
        return;
    /* Never pass an unbounded effect to the clone, even for malformed IPC. */
    if (!ms)
        low = high = 0;
    struct pad *p = &pads[slot];
    if (p->gc && p->id == id && SDL_GameControllerRumble(p->gc, low, high, ms) < 0)
        fprintf(stderr, "pads: P%u rumble: %s\n", slot + 1, SDL_GetError());
}

int main(void)
{
    if (SDL_Init(SDL_INIT_GAMECONTROLLER) < 0) {
        fprintf(stderr, "pads: SDL init: %s\n", SDL_GetError());
        return 1;
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    setvbuf(stdin, NULL, _IONBF, 0); /* no commands hidden from poll */
    struct pollfd input = { .fd = 0, .events = POLLIN };
    for (;;) {
        update();
        int n = poll(&input, 1, 4);
        if (n < 0 && errno != EINTR) {
            perror("pads: poll");
            return 1;
        }
        if (n > 0) {
            char line[96];
            if (!fgets(line, sizeof(line), stdin))
                break;
            rumble(line);
        }
    }
    SDL_Quit();
    return 0;
}
