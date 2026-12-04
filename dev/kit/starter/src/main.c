/* A starter Couchmix game: every controller that's connected is a little
 * blob on the TV. Move with the left stick or the D-pad, A hops (with
 * confetti and a boing), B changes colour. A keyboard is a player too:
 * the arrows or WASD move, Space or Enter hops, X changes colour.
 *
 * Edit this file and save: couchmix dev rebuilds the game and starts it
 * again on the TV. build.py builds it; README.md says what that needs.
 * python3 build.py --desktop plays it on this computer.
 *
 * It draws with SDL3's renderer on a small 640x360 screen that SDL scales
 * up to the TV, and prints its news on stdout, which couchmix dev shows.
 */
#include <SDL3/SDL.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

#define W 640 /* the screen we draw on, scaled to fit the TV */
#define H 360
#define FLOOR 150 /* where the floor starts */
#define MAX_PLAYERS 8
#define MAX_BITS 512
#define RATE 48000
#define SPEED 170.0f
#define GRAVITY 900.0f
#define RADIUS 15.0f

typedef struct {
    Uint8 r, g, b;
} Colour;

static const Colour PALETTE[] = {
    {255, 107, 129}, {255, 199, 84}, {94, 222, 170}, {96, 172, 255},
    {198, 136, 255}, {255, 146, 84}, {120, 232, 240}, {244, 240, 255},
};
#define COLOURS ((int)(sizeof PALETTE / sizeof PALETTE[0]))

typedef struct {
    bool here;        /* false: a free place */
    SDL_Gamepad *pad; /* NULL: the keyboard's player */
    SDL_JoystickID id;
    int colour;
    float x, y;           /* the feet, on the floor */
    float z, vz;          /* a hop's height, and its speed */
    float look_x, look_y; /* where the eyes look */
    float squash;         /* 1 when round, less just after landing */
    float age;            /* seconds since joining: they pop in */
} Player;

typedef struct {
    float x, y, vx, vy, life;
    Colour c;
} Bit;

static Player players[MAX_PLAYERS];
static Bit bits[MAX_BITS];
static SDL_AudioStream *sound;
static float now; /* seconds since the start */

static float clampf(float v, float lo, float hi)
{
    return v < lo ? lo : v > hi ? hi : v;
}

static void colour(SDL_Renderer *r, Colour c, float alpha)
{
    SDL_SetRenderDrawColor(r, c.r, c.g, c.b, (Uint8)(clampf(alpha, 0, 1) * 255));
}

/* A filled ellipse, one row of pixels at a time. */
static void ellipse(SDL_Renderer *r, float cx, float cy, float rx, float ry)
{
    if (rx <= 0 || ry <= 0)
        return;
    SDL_FRect rows[128];
    int n = 0;
    for (float dy = -ry; dy <= ry && n < 128; dy += 1.0f) {
        float half = rx * sqrtf(fmaxf(0, 1 - (dy / ry) * (dy / ry)));
        rows[n++] = (SDL_FRect){cx - half, cy + dy, 2 * half, 1};
    }
    SDL_RenderFillRects(r, rows, n);
}

/* Text in SDL's built-in 8x8 font, centred on x, scale times the size. */
static void text(SDL_Renderer *r, float x, float y, float scale, const char *s)
{
    float w = (float)strlen(s) * SDL_DEBUG_TEXT_FONT_CHARACTER_SIZE * scale;
    SDL_SetRenderScale(r, scale, scale);
    SDL_RenderDebugText(r, (x - w / 2) / scale, y / scale, s);
    SDL_SetRenderScale(r, 1, 1);
}

/* A boing: a tone that slides up and fades. Higher for later players. */
static void boing(int player)
{
    static float buf[RATE / 6];
    if (!sound)
        return;
    /* Don't let a button masher queue up seconds of boings. */
    if (SDL_GetAudioStreamQueued(sound) > (int)sizeof buf)
        SDL_ClearAudioStream(sound);
    float pitch = 260.0f * (1 + 0.15f * (float)player), phase = 0;
    int n = (int)(sizeof buf / sizeof buf[0]);
    for (int i = 0; i < n; i++) {
        float t = (float)i / (float)n;
        phase += 2 * SDL_PI_F * pitch * (1 + 1.5f * t) / RATE;
        buf[i] = sinf(phase) * 0.2f * (1 - t) * (1 - t);
    }
    SDL_PutAudioStreamData(sound, buf, sizeof buf);
}

static void confetti(float x, float y, int count, Colour c)
{
    for (int i = 0; i < MAX_BITS && count > 0; i++) {
        Bit *b = &bits[i];
        if (b->life > 0)
            continue;
        float angle = SDL_randf() * 2 * SDL_PI_F, speed = 60 + SDL_randf() * 160;
        *b = (Bit){x, y, cosf(angle) * speed, sinf(angle) * speed - 120, 0.6f + SDL_randf() * 0.6f, c};
        if (SDL_rand(3) == 0)
            b->c = PALETTE[SDL_rand(COLOURS)];
        count--;
    }
}

static Player *player_of(SDL_JoystickID id)
{
    for (int i = 0; i < MAX_PLAYERS; i++)
        if (players[i].pad && players[i].id == id)
            return &players[i];
    return NULL;
}

static Player *keyboard_player(void)
{
    for (int i = 0; i < MAX_PLAYERS; i++)
        if (players[i].here && !players[i].pad)
            return &players[i];
    return NULL;
}

/* A new player in the first free place, popping in somewhere on the floor. */
static Player *arrive(void)
{
    for (int i = 0; i < MAX_PLAYERS; i++) {
        Player *p = &players[i];
        if (p->here)
            continue;
        *p = (Player){.here = true, .colour = i % COLOURS, .squash = 1};
        p->x = 80 + (float)SDL_rand(W - 160);
        p->y = FLOOR + 60 + (float)SDL_rand(H - FLOOR - 100);
        confetti(p->x, p->y - RADIUS, 30, PALETTE[p->colour]);
        return p;
    }
    return NULL;
}

static void join(SDL_JoystickID id)
{
    if (player_of(id))
        return;
    SDL_Gamepad *pad = SDL_OpenGamepad(id);
    if (!pad) {
        printf("game: can't open a controller: %s\n", SDL_GetError());
        return;
    }
    Player *p = arrive();
    if (!p) {
        SDL_CloseGamepad(pad);
        return;
    }
    p->pad = pad;
    p->id = id;
    const char *pad_name = SDL_GetGamepadName(pad);
    printf("game: player %d joined (%s)\n", (int)(p - players) + 1, pad_name ? pad_name : "controller");
}

static void leave(SDL_JoystickID id)
{
    Player *p = player_of(id);
    if (!p)
        return;
    printf("game: player %d left\n", (int)(p - players) + 1);
    confetti(p->x, p->y - RADIUS, 20, (Colour){140, 130, 170});
    SDL_CloseGamepad(p->pad);
    p->here = false;
    p->pad = NULL;
}

static void hop(Player *p)
{
    if (p->z > 0)
        return;
    p->vz = 330;
    boing((int)(p - players));
    confetti(p->x, p->y - RADIUS, 24, PALETTE[p->colour]);
}

static void recolour(Player *p)
{
    p->colour = (p->colour + 1) % COLOURS;
    confetti(p->x, p->y - RADIUS * 2 - p->z, 12, PALETTE[p->colour]);
}

static void press(SDL_JoystickID id, Uint8 button)
{
    Player *p = player_of(id);
    if (!p)
        return;
    if (button == SDL_GAMEPAD_BUTTON_SOUTH) /* A */
        hop(p);
    else if (button == SDL_GAMEPAD_BUTTON_EAST) /* B */
        recolour(p);
}

/* A keyboard plays as well as a controller: the first key it gets brings
 * its player in, so on a computer with no controller it's player 1. */
static void key(SDL_Scancode code)
{
    int is_hop = code == SDL_SCANCODE_SPACE || code == SDL_SCANCODE_RETURN;
    int is_colour = code == SDL_SCANCODE_X;
    int is_move = code == SDL_SCANCODE_UP || code == SDL_SCANCODE_DOWN || code == SDL_SCANCODE_LEFT
                  || code == SDL_SCANCODE_RIGHT || code == SDL_SCANCODE_W || code == SDL_SCANCODE_A
                  || code == SDL_SCANCODE_S || code == SDL_SCANCODE_D;
    if (!is_hop && !is_colour && !is_move)
        return;
    Player *p = keyboard_player();
    if (!p) {
        if (!(p = arrive()))
            return;
        printf("game: player %d joined (keyboard)\n", (int)(p - players) + 1);
    }
    if (is_hop)
        hop(p);
    else if (is_colour)
        recolour(p);
}

/* Where a player's stick, D-pad or keys point: -1 to 1 each way. */
static void direction(const Player *p, float *ax, float *ay)
{
    if (!p->pad) {
        /* Keys by where they are, so WASD is WASD on any layout. */
        const bool *down = SDL_GetKeyboardState(NULL);
        *ax = (float)((down[SDL_SCANCODE_RIGHT] || down[SDL_SCANCODE_D])
                      - (down[SDL_SCANCODE_LEFT] || down[SDL_SCANCODE_A]));
        *ay = (float)((down[SDL_SCANCODE_DOWN] || down[SDL_SCANCODE_S])
                      - (down[SDL_SCANCODE_UP] || down[SDL_SCANCODE_W]));
        return;
    }
    *ax = SDL_GetGamepadAxis(p->pad, SDL_GAMEPAD_AXIS_LEFTX) / 32767.0f;
    *ay = SDL_GetGamepadAxis(p->pad, SDL_GAMEPAD_AXIS_LEFTY) / 32767.0f;
    if (fabsf(*ax) < 0.2f)
        *ax = 0;
    if (fabsf(*ay) < 0.2f)
        *ay = 0;
    *ax += SDL_GetGamepadButton(p->pad, SDL_GAMEPAD_BUTTON_DPAD_RIGHT)
           - SDL_GetGamepadButton(p->pad, SDL_GAMEPAD_BUTTON_DPAD_LEFT);
    *ay += SDL_GetGamepadButton(p->pad, SDL_GAMEPAD_BUTTON_DPAD_DOWN)
           - SDL_GetGamepadButton(p->pad, SDL_GAMEPAD_BUTTON_DPAD_UP);
}

static void update(float dt)
{
    for (int i = 0; i < MAX_PLAYERS; i++) {
        Player *p = &players[i];
        if (!p->here)
            continue;
        float ax, ay;
        direction(p, &ax, &ay);
        float len = sqrtf(ax * ax + ay * ay);
        if (len > 1)
            ax /= len, ay /= len;
        /* The floor is seen at an angle, so going up and down is slower. */
        p->x = clampf(p->x + ax * SPEED * dt, RADIUS, W - RADIUS);
        p->y = clampf(p->y + ay * SPEED * 0.6f * dt, FLOOR + 10, H - 24);
        float ease = clampf(dt * 12, 0, 1);
        p->look_x += ((len > 0.1f ? ax : 0) - p->look_x) * ease;
        p->look_y += ((len > 0.1f ? ay : 0) - p->look_y) * ease;
        if (p->z > 0 || p->vz > 0) {
            p->vz -= GRAVITY * dt;
            p->z += p->vz * dt;
            if (p->z <= 0) {
                p->z = p->vz = 0;
                p->squash = 0.6f;
            }
        }
        p->squash += (1 - p->squash) * clampf(dt * 10, 0, 1);
        p->age += dt;
    }
    for (int i = 0; i < MAX_BITS; i++) {
        Bit *b = &bits[i];
        if (b->life <= 0)
            continue;
        b->vy += GRAVITY * 0.5f * dt;
        b->x += b->vx * dt;
        b->y += b->vy * dt;
        b->life -= dt;
    }
}

static void draw_player(SDL_Renderer *r, const Player *p, int number)
{
    Colour c = PALETTE[p->colour];
    float pop = p->age < 0.3f ? sinf(p->age / 0.3f * SDL_PI_F / 2) : 1;
    float rx = RADIUS * pop / sqrtf(p->squash), ry = RADIUS * pop * p->squash;
    float cx = p->x, cy = p->y - ry - p->z;

    colour(r, (Colour){0, 0, 0}, 0.35f); /* shadow, smaller the higher it hops */
    float shadow = clampf(1 - p->z / 200, 0.4f, 1);
    ellipse(r, p->x, p->y, RADIUS * shadow * pop, 4 * shadow * pop);

    colour(r, c, 1);
    ellipse(r, cx, cy, rx, ry);
    colour(r, (Colour){255, 255, 255}, 0.35f);
    ellipse(r, cx - rx * 0.4f, cy - ry * 0.45f, rx * 0.25f, ry * 0.18f);

    /* Eyes that look where the blob goes, and blink now and then. */
    float ex = cx + p->look_x * 4, ey = cy - 3 + p->look_y * 3;
    int blinking = fmodf(now + (float)number * 1.7f, 4.0f) < 0.12f;
    for (int side = -1; side <= 1; side += 2) {
        float x = ex + (float)side * 6;
        colour(r, (Colour){255, 255, 255}, 1);
        if (blinking) {
            SDL_RenderFillRect(r, &(SDL_FRect){x - 4, ey, 8, 2});
            continue;
        }
        ellipse(r, x, ey, 4, 5);
        colour(r, (Colour){30, 20, 50}, 1);
        ellipse(r, x + p->look_x * 1.5f, ey + 1 + p->look_y * 1.5f, 2, 2.5f);
    }

    char label[8];
    SDL_snprintf(label, sizeof label, "P%d", number);
    colour(r, c, 1);
    text(r, cx, cy - ry - 14, 1, label);
}

static void draw(SDL_Renderer *r)
{
    SDL_SetRenderDrawColor(r, 22, 18, 40, 255);
    SDL_RenderClear(r);

    /* Twinkling stars, always in the same places. */
    for (int i = 0; i < 48; i++) {
        float x = (float)((i * 97) % W), y = (float)((i * 53) % (FLOOR - 10));
        colour(r, (Colour){255, 255, 255}, 0.25f + 0.25f * sinf(now * 2 + (float)i));
        SDL_RenderFillRect(r, &(SDL_FRect){x, y, 2, 2});
    }

    /* The floor, with lines further apart as it comes closer. */
    SDL_SetRenderDrawColor(r, 36, 30, 64, 255);
    SDL_RenderFillRect(r, &(SDL_FRect){0, FLOOR, W, H - FLOOR});
    SDL_SetRenderDrawColor(r, 48, 40, 84, 255);
    for (int i = 0; i < 10; i++)
        SDL_RenderFillRect(r, &(SDL_FRect){0, FLOOR + (float)(i * i) * 2.2f, W, 1});

    /* The title, one bouncing letter at a time. */
    const char *title = "HELLO, COUCH!";
    float scale = 3, step = SDL_DEBUG_TEXT_FONT_CHARACTER_SIZE * scale;
    float x0 = W / 2.0f - (float)strlen(title) * step / 2;
    for (int i = 0; title[i]; i++) {
        char letter[2] = {title[i], 0};
        colour(r, PALETTE[i % COLOURS], 1);
        float bounce = sinf(now * 4 - (float)i * 0.5f) * 3;
        text(r, x0 + ((float)i + 0.5f) * step, 30 + bounce, scale, letter);
    }
    SDL_SetRenderDrawColor(r, 210, 200, 240, 255);
    text(r, W / 2.0f, 72, 1, "Edit src/main.c and save");

    /* The players, back to front. */
    int order[MAX_PLAYERS], n = 0;
    for (int i = 0; i < MAX_PLAYERS; i++)
        if (players[i].here) {
            int j = n++;
            while (j > 0 && players[order[j - 1]].y > players[i].y) {
                order[j] = order[j - 1];
                j--;
            }
            order[j] = i;
        }
    for (int i = 0; i < n; i++)
        draw_player(r, &players[order[i]], order[i] + 1);

    for (int i = 0; i < MAX_BITS; i++)
        if (bits[i].life > 0) {
            colour(r, bits[i].c, bits[i].life * 2);
            SDL_RenderFillRect(r, &(SDL_FRect){bits[i].x - 1.5f, bits[i].y - 1.5f, 3, 3});
        }

    if (n == 0 && fmodf(now, 1.2f) < 0.8f) {
        SDL_SetRenderDrawColor(r, 255, 255, 255, 255);
        text(r, W / 2.0f, 240, 2, "Connect a controller or press Space");
    }
    SDL_SetRenderDrawColor(r, 130, 120, 170, 255);
    text(r, W / 2.0f, H - 14, 1, "Stick, D-pad or arrows: move   A or Space: hop   B or X: colour");
    SDL_RenderPresent(r);
}

int main(void)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    printf("game: hello from src/main.c\n");
    if (!SDL_Init(SDL_INIT_VIDEO | SDL_INIT_GAMEPAD)) {
        printf("game: no video: %s\n", SDL_GetError());
        return 1;
    }
    SDL_Window *window = SDL_CreateWindow("game", W * 2, H * 2, SDL_WINDOW_RESIZABLE);
    SDL_Renderer *r = window ? SDL_CreateRenderer(window, NULL) : NULL;
    if (!r) {
        printf("game: no renderer: %s\n", SDL_GetError());
        return 1;
    }
    SDL_SetRenderVSync(r, 1);
    SDL_SetRenderLogicalPresentation(r, W, H, SDL_LOGICAL_PRESENTATION_LETTERBOX);
    SDL_SetRenderDrawBlendMode(r, SDL_BLENDMODE_BLEND);

    /* Sound is a nice extra: the game plays on without it. */
    SDL_AudioSpec spec = {SDL_AUDIO_F32, 1, RATE};
    if (SDL_InitSubSystem(SDL_INIT_AUDIO)
        && (sound = SDL_OpenAudioDeviceStream(SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK, &spec, NULL, NULL)))
        SDL_ResumeAudioStreamDevice(sound);
    else
        printf("game: no sound: %s\n", SDL_GetError());

    Uint64 last = SDL_GetTicksNS();
    for (;;) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev)) {
            if (ev.type == SDL_EVENT_QUIT) {
                printf("game: bye\n");
                SDL_Quit();
                return 0;
            } else if (ev.type == SDL_EVENT_GAMEPAD_ADDED) {
                join(ev.gdevice.which);
            } else if (ev.type == SDL_EVENT_GAMEPAD_REMOVED) {
                leave(ev.gdevice.which);
            } else if (ev.type == SDL_EVENT_GAMEPAD_BUTTON_DOWN) {
                press(ev.gbutton.which, ev.gbutton.button);
            } else if (ev.type == SDL_EVENT_KEY_DOWN && !ev.key.repeat) {
                key(ev.key.scancode);
            }
        }
        Uint64 t = SDL_GetTicksNS();
        float dt = clampf((float)(t - last) / 1e9f, 0, 0.05f);
        last = t;
        now += dt;
        update(dt);
        draw(r);
    }
}
