/* The shim's pause notice, as Defold's couchmix extension takes it: found
 * with dlsym, since a game links nothing of ours; asked for, one present
 * more after an S, then the stop, so S goes out a frame later; told by
 * couchmix_pause_state, a pause coming, stopped, resumed, called off by a
 * quick Resume and let go for a quit; counted once though two threads
 * stop. Against the native stub's eglSwapBuffers.
 *   make -C console/runner test */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <poll.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

unsigned int eglSwapBuffers(void *dpy, void *surface);

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: ", __LINE__); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

static int hb, ctl;
static char buf[8192];
static size_t have;

/* The next heartbeat line, waiting up to ms for it; "" on timeout. */
static const char *line(int ms)
{
    static char out[256];
    for (;;) {
        char *nl = memchr(buf, '\n', have);
        if (nl) {
            size_t n = (size_t)(nl - buf);
            memcpy(out, buf, n);
            out[n] = 0;
            memmove(buf, nl + 1, have - n - 1);
            have -= n + 1;
            return out;
        }
        struct pollfd p = {hb, POLLIN, 0};
        if (poll(&p, 1, ms) <= 0)
            return "";
        ssize_t r = read(hb, buf + have, sizeof buf - have);
        if (r <= 0)
            return "";
        have += (size_t)r;
    }
}

/* The next line's kind and frame, as "F 3"; "" on timeout. */
static const char *next(int ms)
{
    static char kf[64];
    const char *l = line(ms);
    const char *sp = strchr(l, ' ');
    sp = sp ? strchr(sp + 1, ' ') : NULL;
    size_t n = sp ? (size_t)(sp - l) : strlen(l);
    snprintf(kf, sizeof kf, "%.*s", (int)n, l);
    return kf;
}

static void ctl_send(const char *c)
{
    if (write(ctl, c, 1) != 1)
        fails++;
    usleep(50000); /* the control thread has it */
}

/* A present on a thread of its own: did it come back within ms, or stop? */
struct present {
    pthread_t t;
    volatile int done;
    int joined;
};
static void *present_thread(void *arg)
{
    eglSwapBuffers(NULL, NULL);
    ((struct present *)arg)->done = 1;
    return NULL;
}
static int present(struct present *p, int ms)
{
    p->done = p->joined = 0;
    pthread_create(&p->t, NULL, present_thread, p);
    for (int i = 0; i < ms / 10 && !p->done; i++)
        usleep(10000);
    if (p->done)
        pthread_join(p->t, NULL), p->joined = 1;
    return p->done;
}
static void let_go(struct present *p)
{
    if (!p->joined)
        pthread_join(p->t, NULL), p->joined = 1;
}

int main(int argc, char **argv)
{
    int (*notice)(int);
    unsigned (*state)(void);
    if (argc > 1 && !strcmp(argv[1], "noctl")) {
        /* No control fd: nothing can pause the game, and it's told so. */
        notice = (int (*)(int))dlsym(RTLD_DEFAULT, "couchmix_pause_notice");
        state = (unsigned (*)(void))dlsym(RTLD_DEFAULT, "couchmix_pause_state");
        return !(notice && state && notice(1) == 0 && state() == 0);
    }
    if (!getenv("COUCHMIX_HEARTBEAT_FD")) {
        int h[2], c[2];
        if (pipe(h) || pipe(c))
            return 2;
        char v[16];
        snprintf(v, sizeof v, "%d", h[1]);
        setenv("COUCHMIX_HEARTBEAT_FD", v, 1);
        pid_t kid = fork();
        if (kid == 0) {
            execl("/proc/self/exe", argv[0], "noctl", (char *)NULL);
            _exit(2);
        }
        int st;
        waitpid(kid, &st, 0);
        if (!WIFEXITED(st) || WEXITSTATUS(st)) {
            fprintf(stderr, "FAIL: without a control fd, the notice wasn't refused (%#x)\n", st);
            return 1;
        }
        snprintf(v, sizeof v, "%d", c[0]);
        setenv("COUCHMIX_CONTROL_FD", v, 1);
        snprintf(v, sizeof v, "%d", h[0]);
        setenv("TEST_HB_READ", v, 1);
        snprintf(v, sizeof v, "%d", c[1]);
        setenv("TEST_CTL_WRITE", v, 1);
        execv("/proc/self/exe", argv);
        return 2;
    }
    hb = atoi(getenv("TEST_HB_READ"));
    ctl = atoi(getenv("TEST_CTL_WRITE"));
    alarm(60); /* a present that never comes back fails the test, not hangs it */
    notice = (int (*)(int))dlsym(RTLD_DEFAULT, "couchmix_pause_notice");
    state = (unsigned (*)(void))dlsym(RTLD_DEFAULT, "couchmix_pause_state");
    CHECK(notice && state, "the shim exports them: %p %p", (void *)notice, (void *)state);
    if (!notice || !state)
        return 1;
    struct present p, p2;
    const char *l;

    eglSwapBuffers(NULL, NULL); /* I, F 1, and the control thread */
    CHECK(!strcmp(next(1000), "I 1"), "loaded first");
    CHECK(!strcmp(next(1000), "F 1"), "a frame");
    CHECK(state() == 0, "nothing yet: %u", state());

    /* Not asked for: the next present stops, as ever. */
    ctl_send("S");
    CHECK(!present(&p, 300), "stopped at once");
    CHECK(!strcmp(next(500), "F 2") && !strcmp(next(500), "S 2"), "S at that frame");
    CHECK(state() == 1, "paused shows while stopped: %u", state());
    ctl_send("R");
    let_go(&p);
    CHECK(!strcmp(next(500), "R 2"), "resumed");
    CHECK(state() == 1 << 1, "one pause, over: %u", state());

    /* Asked for: the present that sees the S lets the game go on, and it
     * sees the pause coming; the next present stops it, a frame on. */
    CHECK(notice(1) == 1, "the console can pause it");
    ctl_send("S");
    CHECK(state() == 1 << 1, "not seen before a present: %u", state());
    CHECK(present(&p, 300), "the notice frame");
    CHECK(state() == (1 << 1 | 1), "a pause coming: %u", state());
    CHECK(!strcmp(next(500), "F 3"), "its frame");
    CHECK(!strcmp(next(150), ""), "and no S yet");
    CHECK(!present(&p, 300), "stopped a frame on");
    CHECK(!strcmp(next(500), "F 4") && !strcmp(next(500), "S 4"), "S at the next frame");
    CHECK(state() == (1 << 1 | 1), "still paused while stopped: %u", state());
    ctl_send("R");
    let_go(&p);
    CHECK(!strcmp(next(500), "R 4"), "resumed");
    CHECK(state() == 2 << 1, "two pauses, over: %u", state());
    CHECK(present(&p, 300) && !strcmp(next(500), "F 5"), "plays on");

    /* A Resume within the notice frame: the pause is called off, and the
     * game never stops. */
    ctl_send("S");
    CHECK(present(&p, 300) && state() == (2 << 1 | 1), "a pause coming: %u", state());
    ctl_send("R");
    CHECK(state() == 2 << 1, "called off, the count the same: %u", state());
    CHECK(present(&p, 300), "not stopped");
    CHECK(!strcmp(next(500), "F 6") && !strcmp(next(500), "F 7") && !strcmp(next(150), ""), "no S");

    /* More than one frame is one: S still within a frame. */
    notice(30);
    ctl_send("S");
    CHECK(present(&p, 300), "one notice frame");
    CHECK(!present(&p, 300), "and no more");
    ctl_send("R");
    let_go(&p);
    CHECK(!strcmp(next(500), "F 8") && !strcmp(next(500), "F 9") && !strcmp(next(500), "S 9"), "S a frame on");
    CHECK(!strcmp(next(500), "R 9"), "resumed");
    CHECK(state() == 3 << 1, "three: %u", state());

    /* Asked for no longer: stopped at once again. */
    notice(0);
    ctl_send("S");
    CHECK(!present(&p, 300), "stopped at once");
    ctl_send("R");
    let_go(&p);
    CHECK(state() == 4 << 1, "four: %u", state());

    /* Two threads stopped (a present on each): one pause. */
    ctl_send("S");
    CHECK(!present(&p, 200) && !present(&p2, 200), "both stopped");
    ctl_send("R");
    let_go(&p);
    let_go(&p2);
    CHECK(state() == 5 << 1, "counted once: %u", state());
    while (*(l = line(100)))
        ;

    /* Close game from the Home menu: stopped after its notice, then let go
     * for the quit, which closes its window next. Not a resume: paused
     * gone, the count the same, and no R. Last: a quit is for good. */
    notice(1);
    ctl_send("S");
    CHECK(present(&p, 300), "the notice frame");
    CHECK(!present(&p, 300), "stopped");
    ctl_send("Q");
    let_go(&p);
    CHECK(state() == 5 << 1, "let go for the quit: %u", state());
    int r_line = 0;
    while (*(l = line(150)))
        r_line |= l[0] == 'R';
    CHECK(!r_line, "no R for a quit");
    ctl_send("S");
    CHECK(present(&p, 300) && present(&p, 300), "quitting: never stopped again");

    printf(fails ? "shim notice test: %d failed\n" : "shim notice test: ok\n", fails);
    return fails != 0;
}
