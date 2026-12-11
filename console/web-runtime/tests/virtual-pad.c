/* Exercise the real helper with SDL's virtual controller in P4. Virtual
 * devices have no evdev path, so supply only that missing piece. */
#include <SDL2/SDL.h>
#include <assert.h>

static const char *path_for_index(int index)
{
    return SDL_JoystickIsVirtual(index) ? "/dev/input/event3" : NULL;
}

#define SDL_GameControllerPathForIndex path_for_index
#define main helper_main
#include "../pads.c"
#undef main

static int vibrated;

static int motors(void *unused, Uint16 low, Uint16 high)
{
    (void)unused;
    if (low == 65535 && high == 32768)
        vibrated = 1;
    return 0;
}

int main(void)
{
    assert(player("/dev/input/event0") == 0);
    assert(player("/dev/input/event4") < 0);
    assert(player("/dev/input/event10") < 0);
    assert(player(NULL) < 0);
    assert(!SDL_Init(SDL_INIT_GAMECONTROLLER));
    SDL_VirtualJoystickDesc desc = {
        .version = SDL_VIRTUAL_JOYSTICK_DESC_VERSION,
        .type = SDL_JOYSTICK_TYPE_GAMECONTROLLER,
        .naxes = SDL_CONTROLLER_AXIS_MAX,
        .nbuttons = SDL_CONTROLLER_BUTTON_MAX,
        .Rumble = motors,
    };
    int idx = SDL_JoystickAttachVirtualEx(&desc);
    assert(idx >= 0);
    SDL_Joystick *js = SDL_JoystickOpen(idx);
    assert(js);
    SDL_GameController *gc = SDL_GameControllerOpen(idx);
    assert(gc);
    SDL_JoystickSetVirtualAxis(js, SDL_CONTROLLER_AXIS_LEFTX, -32768);
    SDL_JoystickSetVirtualAxis(js, SDL_CONTROLLER_AXIS_LEFTY, 32767);
    SDL_JoystickSetVirtualAxis(js, SDL_CONTROLLER_AXIS_TRIGGERLEFT, 32767);
    SDL_JoystickSetVirtualButton(js, SDL_CONTROLLER_BUTTON_A, 1);
    SDL_JoystickSetVirtualButton(js, SDL_CONTROLLER_BUTTON_START, 1);
    SDL_JoystickSetVirtualButton(js, SDL_CONTROLLER_BUTTON_DPAD_UP, 1);
    update();
    fflush(stdout);
    char line[96];
    while (fgets(line, sizeof(line), stdin)) {
        rumble(line);
        if (vibrated) {
            SDL_GameControllerClose(gc);
            SDL_JoystickClose(js);
            assert(!SDL_JoystickDetachVirtual(idx));
            update();
            fflush(stdout);
            vibrated = 0;
        }
    }
    SDL_Quit();
    return 0;
}
