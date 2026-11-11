/* probe: a cart for measuring what the player sees, hears and presses.
 *
 * - Plays a steady 440 Hz tone (an SDL audio callback, 48 kHz), so any gap
 *   or pop on pause and resume is audible and shows up in a recording.
 * - Logs every button change on every pad with the frame number and the
 *   time. After a resume, any edge logged before the first new press is
 *   stale input that leaked through the pause.
 * - Logs a line every 60 frames, so the log shows when frames stop and
 *   start.
 * - Logs each pad slot connecting and disconnecting, and the names SDL
 *   gives the pad.
 * - Rumbles a pad, both motors full, for as long as its A is held, re-armed
 *   every frame, so a rumble test can see it start, stop, and outlive a
 *   pause or not.
 * - Draws the pressed buttons as lit cells and a bar that moves every
 *   frame, so a frozen picture is obvious on the TV.
 * - Counts the frames it has drawn, over all its runs, in its save,
 *   $HOME/probe.sav (as savecart does), written as it quits.
 *
 * A pad's number is its slot: the order SDL opened the pads in, a new pad
 * taking the lowest free number. The buttons are wasmcart's bits, as the
 * bench and the pad tests read them (A is 0x0001). The keyboard is pad 0
 * too, with the dev console's keys: arrows or WASD, Z or Space A, X or
 * Shift B, C X, V Y, Q L, E R, Enter Start, Backspace Select.
 *
 * Frame N is the frame the shim reports as "F N" once it's presented, so
 * an edge's frame compares with the heartbeat's.
 *
 *   --uncapped    present without waiting for vsync (the bench's perf)
 *
 * Lines:
 *   probe: init
 *   probe: edge pad=P frame=N t=MS buttons=0xBBBB was=0xBBBB
 *   probe: slot pad=P connected=0|1 frame=N
 *   probe: name pad=P frame=N vendor=VVVV product=PPPP name="NAME" device="NAME"
 *   probe: rumble pad=P on=0|1 frame=N has=0|1
 *   probe: alive frame=N t=MS delta=MS
 *   probe: quit frame=N count=C, saved, shutting down
 */
#define _GNU_SOURCE
#include <SDL2/SDL.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define W 320
#define H 180
#define RATE 48000
#define MAX_PADS 8
#define ROWS 4 /* pads drawn */
#define MAGIC 0x5A5EDA7Au

/* wasmcart's button bits (console/carts used its ABI v4 until milestone 021). */
#define BTN_A (1u << 0)
#define BTN_B (1u << 1)
#define BTN_X (1u << 2)
#define BTN_Y (1u << 3)
#define BTN_L (1u << 4)
#define BTN_R (1u << 5)
#define BTN_START (1u << 6)
#define BTN_SELECT (1u << 7)
#define BTN_UP (1u << 8)
#define BTN_DOWN (1u << 9)
#define BTN_LEFT (1u << 10)
#define BTN_RIGHT (1u << 11)
#define BTN_L3 (1u << 12)
#define BTN_R3 (1u << 13)
#define BTN_GUIDE (1u << 14)
#define BTN_MISC1 (1u << 15)
#define BTN_PADDLE1 (1u << 16)
#define BTN_PADDLE2 (1u << 17)
#define BTN_PADDLE3 (1u << 18)
#define BTN_PADDLE4 (1u << 19)
#define BTN_TOUCHPAD (1u << 20)

/* SDL's buttons, in SDL_GameControllerButton's order. */
static const uint32_t bit_of[SDL_CONTROLLER_BUTTON_MAX] = {
    BTN_A,     BTN_B,     BTN_X,     BTN_Y,  BTN_SELECT, BTN_GUIDE, BTN_START,
    BTN_L3,    BTN_R3,    BTN_L,     BTN_R,  BTN_UP,     BTN_DOWN,  BTN_LEFT,
    BTN_RIGHT, BTN_MISC1, BTN_PADDLE1, BTN_PADDLE2, BTN_PADDLE3, BTN_PADDLE4, BTN_TOUCHPAD,
};

static const struct {
    SDL_Keycode key;
    uint32_t bit;
} keys[] = {
    {SDLK_z, BTN_A},          {SDLK_SPACE, BTN_A},     {SDLK_x, BTN_B},         {SDLK_LSHIFT, BTN_B},
    {SDLK_RSHIFT, BTN_B},     {SDLK_c, BTN_X},         {SDLK_v, BTN_Y},         {SDLK_q, BTN_L},
    {SDLK_e, BTN_R},          {SDLK_RETURN, BTN_START}, {SDLK_KP_ENTER, BTN_START}, {SDLK_BACKSPACE, BTN_SELECT},
    {SDLK_UP, BTN_UP},        {SDLK_w, BTN_UP},        {SDLK_DOWN, BTN_DOWN},   {SDLK_s, BTN_DOWN},
    {SDLK_LEFT, BTN_LEFT},    {SDLK_a, BTN_LEFT},      {SDLK_RIGHT, BTN_RIGHT}, {SDLK_d, BTN_RIGHT},
};
#define NKEYS (sizeof keys / sizeof keys[0])

struct pad {
    SDL_GameController *gc; /* NULL: the slot is free */
    SDL_JoystickID id;
    uint32_t pad_buttons; /* from the pad */
    uint32_t buttons;     /* what's logged and drawn: the pad's, and the keyboard's on pad 0 */
    int rumbling;
};

static struct pad pads[MAX_PADS];
static int key_held[NKEYS];
static long frame = 1;
static double start_ms;

static double now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1e3 + (double)ts.tv_nsec / 1e6;
}

static double cart_ms(void)
{
    return now_ms() - start_ms;
}

/* ── the tone ──────────────────────────────────────────────────────────── */

static double phase;

static void tone(void *userdata, Uint8 *stream, int len)
{
    (void)userdata;
    float *out = (float *)stream;
    int n = len / (int)(2 * sizeof(float));
    for (int i = 0; i < n; i++) {
        float v = (float)(sin(phase) * 0.2);
        out[2 * i] = out[2 * i + 1] = v;
        phase += 2.0 * M_PI * 440.0 / RATE;
        if (phase >= 2.0 * M_PI)
            phase -= 2.0 * M_PI;
    }
}

/* ── the save ──────────────────────────────────────────────────────────── */

static char save_path[4096], save_part[4200];
static uint32_t count_base;

static void load(void)
{
    const char *home = getenv("HOME");
    snprintf(save_path, sizeof save_path, "%s/probe.sav", home && *home ? home : ".");
    snprintf(save_part, sizeof save_part, "%s.part", save_path);
    unsigned char b[8];
    FILE *f = fopen(save_path, "rb");
    if (!f)
        return;
    if (fread(b, 1, 8, f) == 8 && (b[0] | b[1] << 8 | b[2] << 16 | (uint32_t)b[3] << 24) == MAGIC)
        count_base = b[4] | b[5] << 8 | b[6] << 16 | (uint32_t)b[7] << 24;
    fclose(f);
}

/* 8 bytes, little-endian: the magic, then the count. Written whole to a
 * temporary file and renamed over the last save. */
static int save(uint32_t count)
{
    unsigned char b[8];
    uint32_t v[2] = {MAGIC, count};
    for (int i = 0; i < 8; i++)
        b[i] = (unsigned char)(v[i / 4] >> (8 * (i % 4)));
    FILE *f = fopen(save_part, "wb");
    if (!f)
        return 0;
    int ok = fwrite(b, 1, 8, f) == 8 && fflush(f) == 0 && fsync(fileno(f)) == 0;
    if (fclose(f) != 0 || !ok || rename(save_part, save_path) != 0) {
        unlink(save_part);
        return 0;
    }
    return 1;
}

/* ── pads ──────────────────────────────────────────────────────────────── */

static uint32_t keyboard(void)
{
    uint32_t b = 0;
    for (size_t i = 0; i < NKEYS; i++)
        if (key_held[i])
            b |= keys[i].bit;
    return b;
}

/* The pad's buttons again, from the pad and (pad 0) the keyboard: an edge
 * if they changed. */
static void update(int slot)
{
    struct pad *p = &pads[slot];
    uint32_t now = p->pad_buttons | (slot == 0 ? keyboard() : 0);
    if (now == p->buttons)
        return;
    printf("probe: edge pad=%d frame=%ld t=%.1f buttons=0x%04x was=0x%04x\n", slot, frame, cart_ms(), now,
           p->buttons);
    p->buttons = now;
}

static int slot_of(SDL_JoystickID id)
{
    for (int i = 0; i < MAX_PADS; i++)
        if (pads[i].gc && pads[i].id == id)
            return i;
    return -1;
}

static void added(int index)
{
    SDL_GameController *gc = SDL_GameControllerOpen(index);
    if (!gc) {
        printf("probe: couldn't open pad %d: %s\n", index, SDL_GetError());
        return;
    }
    SDL_JoystickID id = SDL_JoystickInstanceID(SDL_GameControllerGetJoystick(gc));
    if (slot_of(id) >= 0) { /* told twice: it has its slot */
        SDL_GameControllerClose(gc);
        return;
    }
    int slot = 0;
    while (slot < MAX_PADS && pads[slot].gc)
        slot++;
    if (slot == MAX_PADS) {
        printf("probe: no slot for %s\n", SDL_GameControllerName(gc));
        SDL_GameControllerClose(gc);
        return;
    }
    pads[slot].gc = gc;
    pads[slot].id = id;
    pads[slot].pad_buttons = 0;
    printf("probe: slot pad=%d connected=1 frame=%ld\n", slot, frame);
    /* name: SDL's for the pad (its mapping's, when it has one); device:
     * the device's own, which a clone copies from the real pad. */
    const char *name = SDL_GameControllerName(gc);
    const char *device = SDL_JoystickName(SDL_GameControllerGetJoystick(gc));
    printf("probe: name pad=%d frame=%ld vendor=%04x product=%04x name=\"%s\" device=\"%s\"\n", slot, frame,
           SDL_GameControllerGetVendor(gc), SDL_GameControllerGetProduct(gc), name ? name : "",
           device ? device : "");
}

static void removed(SDL_JoystickID id)
{
    int slot = slot_of(id);
    if (slot < 0)
        return;
    SDL_GameControllerClose(pads[slot].gc);
    pads[slot].gc = NULL;
    pads[slot].pad_buttons = 0;
    update(slot);
    printf("probe: slot pad=%d connected=0 frame=%ld\n", slot, frame);
}

static void button(SDL_JoystickID id, int b, int down)
{
    int slot = slot_of(id);
    if (slot < 0 || b < 0 || b >= SDL_CONTROLLER_BUTTON_MAX)
        return;
    if (down)
        pads[slot].pad_buttons |= bit_of[b];
    else
        pads[slot].pad_buttons &= ~bit_of[b];
    update(slot);
}

static void key(SDL_Keycode k, int down)
{
    int hit = 0;
    for (size_t i = 0; i < NKEYS; i++)
        if (keys[i].key == k)
            key_held[i] = down, hit = 1;
    if (hit)
        update(0);
}

/* Both motors full while A is held, re-armed every frame; stopped when
 * it's let go. */
static void rumble(void)
{
    for (int i = 0; i < MAX_PADS; i++) {
        struct pad *p = &pads[i];
        int want = (p->buttons & BTN_A) != 0;
        if (want && p->gc)
            SDL_GameControllerRumble(p->gc, 0xFFFF, 0xFFFF, 100);
        else if (p->rumbling && p->gc)
            SDL_GameControllerRumble(p->gc, 0, 0, 0);
        if (want != p->rumbling) {
            printf("probe: rumble pad=%d on=%d frame=%ld has=%d\n", i, want, frame,
                   p->gc ? SDL_GameControllerHasRumble(p->gc) == SDL_TRUE : 0);
            p->rumbling = want;
        }
    }
}

/* ── the picture ───────────────────────────────────────────────────────── */

static void fill(SDL_Renderer *r, int x, int y, int w, int h, Uint8 cr, Uint8 cg, Uint8 cb)
{
    SDL_Rect rect = {x, y, w, h};
    SDL_SetRenderDrawColor(r, cr, cg, cb, 255);
    SDL_RenderFillRect(r, &rect);
}

static void draw(SDL_Renderer *r)
{
    SDL_SetRenderDrawColor(r, 16, 16, 32, 255);
    SDL_RenderClear(r);
    /* One row of 14 cells per pad, lit while that button is down. */
    for (int i = 0; i < ROWS; i++) {
        int y = 20 + i * 30;
        Uint8 base = pads[i].gc ? 60 : 30, base_b = pads[i].gc ? 80 : 40;
        for (int b = 0; b < 14; b++) {
            if (pads[i].buttons & (1u << b))
                fill(r, 16 + b * 20, y, 16, 20, 255, 200, 40);
            else
                fill(r, 16 + b * 20, y, 16, 20, base, base, base_b);
        }
    }
    /* The moving bar: a frozen frame is easy to spot. */
    fill(r, (int)(frame % W), H - 24, 8, 16, 80, 220, 120);
}

int main(int argc, char **argv)
{
    int uncapped = 0;
    for (int i = 1; i < argc; i++)
        if (!strcmp(argv[i], "--uncapped"))
            uncapped = 1;
    setvbuf(stdout, NULL, _IOLBF, 0);
    start_ms = now_ms();
    printf("probe: init\n");
    load();

    if (SDL_Init(SDL_INIT_VIDEO | SDL_INIT_GAMECONTROLLER) != 0) {
        printf("probe: no video: %s\n", SDL_GetError());
        return 3;
    }
    SDL_Window *win = SDL_CreateWindow("probe", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED, W * 4, H * 4,
                                       SDL_WINDOW_RESIZABLE);
    SDL_Renderer *r = win ? SDL_CreateRenderer(win, -1, uncapped ? 0 : SDL_RENDERER_PRESENTVSYNC) : NULL;
    if (!r) {
        printf("probe: no renderer: %s\n", SDL_GetError());
        return 3;
    }
    SDL_RenderSetLogicalSize(r, W, H);

    if (SDL_InitSubSystem(SDL_INIT_AUDIO) != 0) {
        printf("probe: no audio: %s\n", SDL_GetError());
    } else {
        SDL_AudioSpec want = {0}, have;
        want.freq = RATE;
        want.format = AUDIO_F32SYS;
        want.channels = 2;
        want.samples = 1024;
        want.callback = tone;
        SDL_AudioDeviceID dev = SDL_OpenAudioDevice(NULL, 0, &want, &have, 0);
        if (dev)
            SDL_PauseAudioDevice(dev, 0);
        else
            printf("probe: no audio: %s\n", SDL_GetError());
    }

    double last = cart_ms();
    for (;; frame++) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev)) {
            switch (ev.type) {
            case SDL_QUIT: {
                uint32_t count = count_base + (uint32_t)(frame - 1);
                int ok = save(count);
                printf("probe: quit frame=%ld count=%u, %s, shutting down\n", frame, count,
                       ok ? "saved" : "save failed");
                SDL_Quit();
                return 0;
            }
            case SDL_CONTROLLERDEVICEADDED:
                added(ev.cdevice.which);
                break;
            case SDL_CONTROLLERDEVICEREMOVED:
                removed(ev.cdevice.which);
                break;
            case SDL_CONTROLLERBUTTONDOWN:
            case SDL_CONTROLLERBUTTONUP:
                button(ev.cbutton.which, ev.cbutton.button, ev.cbutton.state == SDL_PRESSED);
                break;
            case SDL_KEYDOWN:
            case SDL_KEYUP:
                if (!ev.key.repeat)
                    key(ev.key.keysym.sym, ev.type == SDL_KEYDOWN);
                break;
            }
        }
        rumble();
        double t = cart_ms();
        if (frame % 60 == 0)
            printf("probe: alive frame=%ld t=%.1f delta=%.2f\n", frame, t, t - last);
        last = t;
        draw(r);
        SDL_RenderPresent(r);
    }
}
