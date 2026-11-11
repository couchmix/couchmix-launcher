/* Godot-style idle loops: a native executable with no linked graphics or
 * SDL library, taking eglSwapBuffers from dlopen(RTLD_LOCAL). Its main
 * thread's short nanosleeps keep a still screen alive and can pause it;
 * a sleeping worker must not hide a main thread stuck in its own code.
 * CLOCK_MONOTONIC_RAW is game time, excluding a pause, while the clocks
 * used for host deadlines and wall time keep advancing. Fresh and
 * infrequent clock readers share that game clock, including after the
 * supervisor disappears and the heartbeat pipe fails with EPIPE.
 *
 * Short sleeps and zero-timeout polls are cooperative checkpoint
 * heuristics, not proof of event processing or useful game progress. The
 * "sleep-stall" case deliberately only sleeps: it still qualifies. A busy
 * spin or one arbitrary long sleep does not.
 *
 * Each case execs a fresh child so the first-present thread and preload
 * environment are real. The parent watches its heartbeat and progress
 * through separate pipes; it never presents. argv[1] is the path to
 * libnative-stub.so. Link with -ldl -lpthread only, run with LD_PRELOAD.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: ", __LINE__); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

static double clock_ms(clockid_t clock)
{
    struct timespec t;
    if (clock_gettime(clock, &t)) {
        perror("clock_gettime");
        exit(2);
    }
    return t.tv_sec * 1000.0 + t.tv_nsec / 1000000.0;
}

static int sleep_ms(long ms, struct timespec *remaining)
{
    struct timespec request = {ms / 1000, ms % 1000 * 1000000};
    return nanosleep(&request, remaining);
}

struct clocks { double raw, mono, real; };

static struct clocks clocks_now(void)
{
    return (struct clocks){clock_ms(CLOCK_MONOTONIC_RAW), clock_ms(CLOCK_MONOTONIC), clock_ms(CLOCK_REALTIME)};
}

static void report_delta(int fd, char kind, struct clocks before)
{
    struct clocks after = clocks_now();
    dprintf(fd, "%c %.3f %.3f %.3f\n", kind, after.raw - before.raw, after.mono - before.mono,
            after.real - before.real);
}

static void report_clocks(int fd, struct clocks before) { report_delta(fd, 'D', before); }

struct stream {
    int fd;
    char buf[4096];
    size_t used;
};

/* One whole line, with a total timeout rather than a timeout per read. */
static int read_line(struct stream *s, int ms, char *out, size_t size)
{
    double until = clock_ms(CLOCK_MONOTONIC) + ms;
    for (;;) {
        char *nl = memchr(s->buf, '\n', s->used);
        if (nl) {
            size_t n = (size_t)(nl - s->buf);
            snprintf(out, size, "%.*s", (int)n, s->buf);
            memmove(s->buf, nl + 1, s->used - n - 1);
            s->used -= n + 1;
            return 1;
        }
        int left = (int)(until - clock_ms(CLOCK_MONOTONIC));
        if (left < 0 || s->used == sizeof s->buf)
            return 0;
        struct pollfd p = {s->fd, POLLIN, 0};
        int ready = poll(&p, 1, left);
        if (ready < 0 && errno == EINTR)
            continue;
        if (ready <= 0)
            return 0;
        ssize_t n = read(s->fd, s->buf + s->used, sizeof s->buf - s->used);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return 0;
        s->used += (size_t)n;
    }
}

static int wait_kind(struct stream *s, char kind, int ms, char *out, size_t size)
{
    double until = clock_ms(CLOCK_MONOTONIC) + ms;
    for (;;) {
        int left = (int)(until - clock_ms(CLOCK_MONOTONIC));
        if (left < 0 || !read_line(s, left, out, size))
            return 0;
        if (out[0] == kind)
            return 1;
    }
}

struct child {
    pid_t pid;
    struct stream heartbeat, progress;
    int control, command;
};

static void env_fd(const char *name, int fd)
{
    char value[32];
    snprintf(value, sizeof value, "%d", fd);
    setenv(name, value, 1);
}

static struct child start_child(const char *library, const char *mode)
{
    int h[2], c[2], p[2], command[2];
    if (pipe(h) || pipe(c) || pipe(p) || pipe(command)) {
        perror("pipe");
        exit(2);
    }
    pid_t pid = fork();
    if (pid < 0) {
        perror("fork");
        exit(2);
    }
    if (!pid) {
        close(h[0]);
        close(c[1]);
        close(p[0]);
        close(command[1]);
        if (!strcmp(mode, "inactive")) {
            unsetenv("COUCHMIX_HEARTBEAT_FD");
            unsetenv("COUCHMIX_CONTROL_FD");
        } else {
            env_fd("COUCHMIX_HEARTBEAT_FD", h[1]);
            env_fd("COUCHMIX_CONTROL_FD", c[0]);
        }
        env_fd("TEST_IDLE_PROGRESS", p[1]);
        env_fd("TEST_IDLE_COMMAND", command[0]);
        execl("/proc/self/exe", "shim_idle_test", library, "--child", mode, (char *)NULL);
        perror("exec");
        _exit(2);
    }
    close(h[1]);
    close(c[0]);
    close(p[1]);
    close(command[0]);
    return (struct child){.pid = pid, .heartbeat = {.fd = h[0]}, .progress = {.fd = p[0]},
                          .control = c[1], .command = command[1]};
}

static void send_byte(int fd, char byte)
{
    CHECK(write(fd, &byte, 1) == 1, "send %c: %s", byte, strerror(errno));
}

static void finish_child(struct child *c)
{
    int status = 0, done = 0;
    double until = clock_ms(CLOCK_MONOTONIC) + 3000;
    while (clock_ms(CLOCK_MONOTONIC) < until) {
        pid_t got = waitpid(c->pid, &status, WNOHANG);
        if (got == c->pid) {
            done = 1;
            break;
        }
        if (got < 0 && errno != EINTR)
            break;
        sleep_ms(10, NULL);
    }
    CHECK(done, "child did not exit");
    if (!done) {
        kill(c->pid, SIGKILL);
        waitpid(c->pid, &status, 0);
    }
    CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 0, "child status %#x", status);
    close(c->heartbeat.fd);
    close(c->progress.fd);
    close(c->control);
    close(c->command);
}

static volatile sig_atomic_t stop_main, interrupted;
static _Atomic int stop_worker, worker_sleeps;
static _Atomic int stop_clock_reader;
static int progress_fd;

static void stop_signal(int sig) { stop_main = 1; }
static void interrupt_signal(int sig) { interrupted = 1; }

static void *worker(void *arg)
{
    int polling = *(int *)arg;
    dprintf(progress_fd, "W\n");
    while (!atomic_load(&stop_worker)) {
        if (polling) {
            poll(NULL, 0, 0);
            poll(NULL, 0, 10);
        } else {
            sleep_ms(10, NULL);
        }
        atomic_fetch_add(&worker_sleeps, 1);
    }
    return NULL;
}

struct clock_sample { double raw, mono; };

static void *sample_clock(void *arg)
{
    struct clock_sample *sample = arg;
    sample->raw = clock_ms(CLOCK_MONOTONIC_RAW);
    sample->mono = clock_ms(CLOCK_MONOTONIC);
    return NULL;
}

/* This thread takes RAW samples only on request, so a per-thread clamp
 * cannot hide an inconsistent pause offset behind frequent prior reads.
 * N creates a reader with no prior sample at all, including during pause
 * and while the first-present thread is resuming. */
static void *clock_reader(void *arg)
{
    int command = *(int *)arg;
    struct clock_sample sample;
    sample_clock(&sample);
    dprintf(progress_fd, "I %.6f %.6f\n", sample.raw, sample.mono);
    char request;
    for (;;) {
        ssize_t n = read(command, &request, 1);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0 || request == 'D')
            break;
        if (request == 'N') {
            pthread_t fresh;
            if (pthread_create(&fresh, NULL, sample_clock, &sample))
                break;
            pthread_join(fresh, NULL);
        } else if (request == 'I') {
            sample_clock(&sample);
        } else {
            continue;
        }
        dprintf(progress_fd, "%c %.6f %.6f\n", request, sample.raw, sample.mono);
    }
    atomic_store(&stop_clock_reader, 1);
    return NULL;
}

static int child_main(const char *library, const char *mode)
{
    alarm(20);
    progress_fd = atoi(getenv("TEST_IDLE_PROGRESS"));
    int command = atoi(getenv("TEST_IDLE_COMMAND"));
    void *lib = dlopen(library, RTLD_NOW | RTLD_LOCAL);
    unsigned int (*swap)(void *, void *) = lib ? dlsym(lib, "eglSwapBuffers") : NULL;
    if (!swap) {
        fprintf(stderr, "shim idle test: cannot load %s: %s\n", library, dlerror());
        return 2;
    }
    if (strcmp(mode, "before-present") && swap(NULL, NULL) != 1)
        return 2;
    struct clocks before = clocks_now();
    dprintf(progress_fd, "B\n");

    if (!strcmp(mode, "inactive") || !strcmp(mode, "before-present")) {
        int loops = !strcmp(mode, "inactive") ? 6 : 70;
        for (int i = 0; i < loops; i++)
            if (sleep_ms(10, NULL))
                return 2;
        report_clocks(progress_fd, before);
        return 0;
    }
    if (!strcmp(mode, "long-sleep")) {
        if (sleep_ms(750, NULL))
            return 2;
        report_clocks(progress_fd, before);
        return 0;
    }
    if (!strcmp(mode, "poll-semantics")) {
        int fds[2];
        if (pipe(fds) || write(fds[1], "x", 1) != 1)
            return 2;
        poll(NULL, 0, 250); /* the parent requests pause before the ready poll */
        struct pollfd p = {fds[0], POLLIN, POLLERR};
        errno = E2BIG;
        int rc = poll(&p, 1, 0), error = errno;
        CHECK(rc == 1 && p.revents == POLLIN && error == E2BIG,
              "ready poll survives pause with result/revents/errno: %d %#x %d", rc, p.revents, error);
        char byte;
        CHECK(read(fds[0], &byte, 1) == 1 && byte == 'x', "poll did not consume the ready byte");
        p.revents = POLLERR;
        errno = EDOM;
        rc = poll(&p, 1, 0), error = errno;
        CHECK(rc == 0 && p.revents == 0 && error == EDOM,
              "empty poll preserves result/revents/errno: %d %#x %d", rc, p.revents, error);
        close(fds[0]);
        errno = ERANGE;
        rc = poll(&p, 1, 0), error = errno;
        CHECK(rc == 1 && p.revents == POLLNVAL && error == ERANGE,
              "closed fd preserves POLLNVAL: %d %#x %d", rc, p.revents, error);
        close(fds[1]);
        /* Call through a pointer so compiler access annotations do not
         * reject the deliberately bad user buffer before libc sees it. */
        int (*bad_poll)(struct pollfd *, nfds_t, int) = dlsym(RTLD_DEFAULT, "poll");
        if (!bad_poll)
            return 2;
        errno = 0;
        rc = bad_poll(NULL, 1, 0), error = errno;
        CHECK(rc == -1 && error == EFAULT, "failed poll retains EFAULT: %d %d", rc, error);
        dprintf(progress_fd, "V\n");
        return fails != 0;
    }
    if (!strcmp(mode, "finite-poll") || !strcmp(mode, "infinite-poll")) {
        int infinite = !strcmp(mode, "infinite-poll");
        struct pollfd p = {command, POLLIN, POLLERR};
        int rc = poll(&p, 1, infinite ? -1 : 750);
        CHECK(rc == (infinite ? 1 : 0) && p.revents == (infinite ? POLLIN : 0),
              "blocking poll returns its original result: %d %#x", rc, p.revents);
        dprintf(progress_fd, "L\n");
        return fails != 0;
    }
    if (!strcmp(mode, "poll-idle")) {
        for (;;) {
            struct pollfd p = {command, POLLIN, 0};
            int rc = poll(&p, 1, 0);
            if (rc < 0)
                return 2;
            dprintf(progress_fd, "T\n");
            if (rc > 0)
                break;
            /* Avoid busy spinning without introducing a nanosleep
             * checkpoint: only the zero-timeout poll may acknowledge S. */
            poll(NULL, 0, 10);
        }
        report_clocks(progress_fd, before);
        return 0;
    }
    if (!strcmp(mode, "sleep-stall") || !strcmp(mode, "epipe")) {
        for (;;) {
            if (sleep_ms(10, NULL))
                return 2;
            dprintf(progress_fd, "T\n");
            struct pollfd p = {command, POLLIN, 0};
            if (poll(&p, 1, 1) > 0) {
                char request;
                if (read(command, &request, 1) != 1)
                    return 2;
                if (request == 'E') {
                    /* The parent closed its heartbeat reader. This
                     * present forces EPIPE; losing that fd must not
                     * change the virtual clock's accumulated offset. */
                    struct clocks at_disconnect = clocks_now();
                    swap(NULL, NULL);
                    report_delta(progress_fd, 'E', at_disconnect);
                }
                break;
            }
        }
        report_clocks(progress_fd, before);
        return 0;
    }
    if (!strcmp(mode, "clock-readers")) {
        pthread_t reader;
        if (pthread_create(&reader, NULL, clock_reader, &command))
            return 2;
        while (!atomic_load(&stop_clock_reader))
            if (sleep_ms(10, NULL))
                return 2;
        pthread_join(reader, NULL);
        return 0;
    }
    if (!strcmp(mode, "interrupt")) {
        struct sigaction sa = {.sa_handler = interrupt_signal};
        sigemptyset(&sa.sa_mask);
        if (sigaction(SIGALRM, &sa, NULL))
            return 2;
        /* The kernel interrupts the short sleep, independent of when the
         * parent is scheduled. No SA_RESTART: nanosleep must return EINTR
         * and its remaining duration unchanged by the idle checkpoint. */
        struct itimerval timer = {.it_value = {.tv_usec = 20000}};
        struct timespec request = {.tv_nsec = 100000000}, remaining = {0};
        if (setitimer(ITIMER_REAL, &timer, NULL))
            return 2;
        int result = nanosleep(&request, &remaining);
        int error = errno;
        timer.it_value.tv_usec = 0;
        setitimer(ITIMER_REAL, &timer, NULL);
        dprintf(progress_fd, "N %d %d %d %.3f %ld %ld\n", result, error, (int)interrupted,
                remaining.tv_sec * 1000.0 + remaining.tv_nsec / 1000000.0,
                (long)request.tv_sec, request.tv_nsec);
        return 0;
    }
    struct sigaction sa = {.sa_handler = stop_signal};
    sigemptyset(&sa.sa_mask);
    if (sigaction(SIGUSR1, &sa, NULL))
        return 2;
    pthread_t thread;
    int polling = !strcmp(mode, "poll-background");
    int background = polling || !strcmp(mode, "background");
    if (background && pthread_create(&thread, NULL, worker, &polling))
        return 2;
    /* No sleep, event pump, or present on the thread that last presented. */
    volatile unsigned long spins = 0;
    while (!stop_main)
        spins++;
    atomic_store(&stop_worker, 1);
    if (background)
        pthread_join(thread, NULL);
    dprintf(progress_fd, "C %d\n", atomic_load(&worker_sleeps));
    return 0;
}

static void expect_first_frame(struct child *c)
{
    char line[256];
    CHECK(wait_kind(&c->heartbeat, 'I', 1000, line, sizeof line), "loaded");
    CHECK(wait_kind(&c->heartbeat, 'F', 1000, line, sizeof line), "first frame");
}

static void idle_case(const char *library, const char *mode)
{
    struct child c = start_child(library, mode);
    char line[256];
    expect_first_frame(&c);
    CHECK(wait_kind(&c.heartbeat, 'H', 2000, line, sizeof line),
          "%s loop qualifies even without event progress", mode);
    send_byte(c.control, 'S');
    CHECK(wait_kind(&c.heartbeat, 'S', 1500, line, sizeof line), "idle loop acknowledges pause");
    double paused_at = clock_ms(CLOCK_MONOTONIC);
    /* Progress written before S may already be in the pipe. Drain it,
     * then check that a pause heartbeat arrives without game progress. */
    while (read_line(&c.progress, 0, line, sizeof line))
        ;
    CHECK(wait_kind(&c.heartbeat, 'P', 1500, line, sizeof line), "paused heartbeat");
    CHECK(!read_line(&c.progress, 200, line, sizeof line), "main sleep returned during pause: %s", line);
    send_byte(c.control, 'R');
    CHECK(wait_kind(&c.heartbeat, 'R', 1000, line, sizeof line), "resume heartbeat");
    double paused_ms = clock_ms(CLOCK_MONOTONIC) - paused_at;
    CHECK(wait_kind(&c.progress, 'T', 1000, line, sizeof line), "main loop resumes");
    send_byte(c.command, 'D');
    int got = wait_kind(&c.progress, 'D', 1000, line, sizeof line);
    CHECK(got, "elapsed clocks reported");
    if (got) {
        double raw = 0, mono = 0, real = 0;
        CHECK(sscanf(line, "D %lf %lf %lf", &raw, &mono, &real) == 3, "clock report: %s", line);
        CHECK(paused_ms >= 450, "observed a real pause: %.3f ms", paused_ms);
        CHECK(mono - raw >= paused_ms - 150 && mono - raw <= paused_ms + 200,
              "RAW excludes pause: raw %.3f mono %.3f pause %.3f ms", raw, mono, paused_ms);
        CHECK(real - mono > -50 && real - mono < 50,
              "REALTIME and MONOTONIC include pause: real %.3f mono %.3f ms", real, mono);
        CHECK(raw >= 350, "RAW includes active idle time: %.3f ms", raw);
    }
    finish_child(&c);
}

static void busy_case(const char *library, int background)
{
    const char *mode = background == 2 ? "poll-background" : background ? "background" : "busy";
    struct child c = start_child(library, mode);
    char line[256] = "";
    expect_first_frame(&c);
    CHECK(wait_kind(&c.progress, background ? 'W' : 'B', 1000, line, sizeof line), "busy case started");
    CHECK(!read_line(&c.heartbeat, 750, line, sizeof line),
          "%s hides a stuck main thread with %s", mode, line);
    send_byte(c.control, 'S');
    CHECK(!read_line(&c.heartbeat, 750, line, sizeof line),
          "%s acknowledges pause without main progress: %s", mode, line);
    send_byte(c.control, 'R');
    CHECK(kill(c.pid, SIGUSR1) == 0, "stop busy child");
    int got = wait_kind(&c.progress, 'C', 1000, line, sizeof line);
    CHECK(got, "busy loop finished");
    if (got && background) {
        int sleeps = 0;
        CHECK(sscanf(line, "C %d", &sleeps) == 1 && sleeps >= 10, "worker completed iterations: %s", line);
    }
    finish_child(&c);
}

static void passthrough_case(const char *library, const char *mode)
{
    struct child c = start_child(library, mode);
    char line[256] = "";
    CHECK(!read_line(&c.heartbeat, 1500, line, sizeof line), "%s emitted heartbeat: %s", mode, line);
    int got = wait_kind(&c.progress, 'D', 1000, line, sizeof line);
    CHECK(got, "%s completed its sleeps", mode);
    if (got) {
        double raw = 0, mono = 0, real = 0;
        CHECK(sscanf(line, "D %lf %lf %lf", &raw, &mono, &real) == 3, "clock report: %s", line);
        CHECK(raw >= 40 && mono - raw > -50 && mono - raw < 50 && real - mono > -50 && real - mono < 50,
              "%s clocks pass through: %s", mode, line);
    }
    finish_child(&c);
}

static void interrupt_case(const char *library)
{
    struct child c = start_child(library, "interrupt");
    char line[256];
    expect_first_frame(&c);
    int got = wait_kind(&c.progress, 'N', 1000, line, sizeof line);
    CHECK(got, "interrupted sleep returned");
    if (got) {
        int result = 0, error = 0, signaled = 0;
        double remaining = 0;
        long sec = 0, ns = 0;
        CHECK(sscanf(line, "N %d %d %d %lf %ld %ld", &result, &error, &signaled, &remaining, &sec, &ns) == 6,
              "interrupted report: %s", line);
        CHECK(result == -1 && error == EINTR && signaled == 1, "nanosleep preserves EINTR: %s", line);
        CHECK(remaining > 0 && remaining <= 100, "nanosleep preserves remaining duration: %s", line);
        CHECK(sec == 0 && ns == 100000000, "request is unchanged: %s", line);
    }
    finish_child(&c);
}

static void long_sleep_case(const char *library)
{
    struct child c = start_child(library, "long-sleep");
    char line[256] = "";
    expect_first_frame(&c);
    CHECK(wait_kind(&c.progress, 'B', 1000, line, sizeof line), "long sleep started");
    send_byte(c.control, 'S');
    int heartbeat = read_line(&c.heartbeat, 1500, line, sizeof line);
    CHECK(!heartbeat, "an arbitrary long sleep is not an idle checkpoint: %s", line);
    if (heartbeat)
        send_byte(c.control, 'R'); /* let an incorrectly paused child end */
    CHECK(wait_kind(&c.progress, 'D', 1000, line, sizeof line), "long sleep returns normally");
    finish_child(&c);
}

static void poll_semantics_case(const char *library)
{
    struct child c = start_child(library, "poll-semantics");
    char line[256];
    expect_first_frame(&c);
    send_byte(c.control, 'S');
    CHECK(wait_kind(&c.heartbeat, 'S', 1500, line, sizeof line), "ready poll acknowledges pause");
    send_byte(c.control, 'R');
    CHECK(wait_kind(&c.heartbeat, 'R', 1000, line, sizeof line), "ready poll resumes");
    CHECK(wait_kind(&c.progress, 'V', 1000, line, sizeof line), "poll semantics checks completed");
    finish_child(&c);
}

static void blocking_poll_case(const char *library, int infinite)
{
    const char *mode = infinite ? "infinite-poll" : "finite-poll";
    struct child c = start_child(library, mode);
    char line[256] = "";
    expect_first_frame(&c);
    CHECK(wait_kind(&c.progress, 'B', 1000, line, sizeof line), "%s started", mode);
    send_byte(c.control, 'S');
    int heartbeat = read_line(&c.heartbeat, 650, line, sizeof line);
    CHECK(!heartbeat, "%s does not emit while blocked: %s", mode, line);
    if (infinite)
        send_byte(c.command, 'D'); /* readiness ends the infinite wait */
    if (!heartbeat)
        heartbeat = read_line(&c.heartbeat, 1000, line, sizeof line);
    CHECK(!heartbeat, "%s completion is not a checkpoint: %s", mode, line);
    if (heartbeat)
        send_byte(c.control, 'R');
    CHECK(wait_kind(&c.progress, 'L', 1000, line, sizeof line), "%s returns normally", mode);
    finish_child(&c);
}

static struct clock_sample receive_sample(struct child *c, char kind)
{
    char line[256] = "";
    struct clock_sample sample = {0};
    int got = wait_kind(&c->progress, kind, 1000, line, sizeof line);
    CHECK(got, "clock sample %c arrived", kind);
    if (got)
        CHECK(sscanf(line + 1, "%lf %lf", &sample.raw, &sample.mono) == 2, "clock sample: %s", line);
    return sample;
}

static struct clock_sample request_sample(struct child *c, char kind)
{
    send_byte(c->command, kind);
    return receive_sample(c, kind);
}

static void clock_readers_case(const char *library)
{
    struct child c = start_child(library, "clock-readers");
    char line[256];
    expect_first_frame(&c);
    struct clock_sample initial = receive_sample(&c, 'I');
    double paused_total = 0;
    for (int cycle = 0; cycle < 2; cycle++) {
        send_byte(c.control, 'S');
        CHECK(wait_kind(&c.heartbeat, 'S', 1000, line, sizeof line), "reader pause %d", cycle);
        double paused_at = clock_ms(CLOCK_MONOTONIC);
        struct clock_sample frozen = request_sample(&c, 'I');
        struct clock_sample fresh = request_sample(&c, 'N');
        CHECK(fresh.raw - frozen.raw > -0.05 && fresh.raw - frozen.raw < 0.05,
              "new reader shares frozen RAW: %.6f versus %.6f", fresh.raw, frozen.raw);
        CHECK(wait_kind(&c.heartbeat, 'P', 1500, line, sizeof line), "reader paused heartbeat %d", cycle);
        struct clock_sample late = request_sample(&c, 'I');
        struct clock_sample late_fresh = request_sample(&c, 'N');
        CHECK(late.mono - frozen.mono >= 350, "host clock advances during pause: %.3f ms",
              late.mono - frozen.mono);
        CHECK(late.raw - frozen.raw > -0.05 && late.raw - frozen.raw < 0.05 &&
              late_fresh.raw - frozen.raw > -0.05 && late_fresh.raw - frozen.raw < 0.05,
              "infrequent and new readers stay frozen across pause: %.6f %.6f %.6f",
              frozen.raw, late.raw, late_fresh.raw);

        /* Start a thread with no previous clock reading as the stopped
         * thread resumes. Its first sample must not double-subtract the
         * pause, something a per-thread monotonic floor cannot repair. */
        send_byte(c.command, 'N');
        send_byte(c.control, 'R');
        CHECK(wait_kind(&c.heartbeat, 'R', 1000, line, sizeof line), "reader resume %d", cycle);
        paused_total += clock_ms(CLOCK_MONOTONIC) - paused_at;
        struct clock_sample transition = receive_sample(&c, 'N');
        CHECK(transition.raw >= late.raw - 0.05 &&
              transition.raw - late.raw <= transition.mono - late.mono + 20,
              "new reader during resume has consistent time: RAW delta %.3f host delta %.3f ms",
              transition.raw - late.raw, transition.mono - late.mono);
        struct clock_sample resumed = request_sample(&c, 'I');
        fresh = request_sample(&c, 'N');
        double disagreement = (fresh.raw - resumed.raw) - (fresh.mono - resumed.mono);
        CHECK(disagreement > -20 && disagreement < 20,
              "new and infrequent readers share resumed offset: %.3f ms", disagreement);
        double excluded = (resumed.mono - initial.mono) - (resumed.raw - initial.raw);
        CHECK(excluded >= paused_total - 150 && excluded <= paused_total + 200,
              "all readers retain accumulated pauses: excluded %.3f paused %.3f ms", excluded, paused_total);
    }
    send_byte(c.command, 'D');
    finish_child(&c);
}

static void epipe_case(const char *library)
{
    struct child c = start_child(library, "epipe");
    char line[256] = "";
    expect_first_frame(&c);
    send_byte(c.control, 'S');
    CHECK(wait_kind(&c.heartbeat, 'S', 1000, line, sizeof line), "pause before supervisor disappears");
    double paused_at = clock_ms(CLOCK_MONOTONIC);
    CHECK(wait_kind(&c.heartbeat, 'P', 1500, line, sizeof line), "measured pause before EPIPE");
    send_byte(c.control, 'R');
    CHECK(wait_kind(&c.heartbeat, 'R', 1000, line, sizeof line), "resume before EPIPE");
    double paused_ms = clock_ms(CLOCK_MONOTONIC) - paused_at;
    close(c.heartbeat.fd);
    c.heartbeat.fd = -1;
    send_byte(c.command, 'E');
    int got = wait_kind(&c.progress, 'E', 1000, line, sizeof line);
    CHECK(got, "present returned after EPIPE");
    if (got) {
        double raw = 0, mono = 0, real = 0;
        CHECK(sscanf(line, "E %lf %lf %lf", &raw, &mono, &real) == 3, "EPIPE clock report: %s", line);
        CHECK(raw >= 0 && raw - mono > -50 && raw - mono < 50,
              "losing heartbeat fd does not jump RAW forward: %s", line);
    }
    got = wait_kind(&c.progress, 'D', 1000, line, sizeof line);
    CHECK(got, "total elapsed after EPIPE");
    if (got) {
        double raw = 0, mono = 0, real = 0;
        CHECK(sscanf(line, "D %lf %lf %lf", &raw, &mono, &real) == 3, "EPIPE total report: %s", line);
        CHECK(mono - raw >= paused_ms - 150 && mono - raw <= paused_ms + 200,
              "accumulated offset survives EPIPE: raw %.3f mono %.3f paused %.3f ms", raw, mono, paused_ms);
    }
    finish_child(&c);
}

int main(int argc, char **argv)
{
    if (argc == 4 && !strcmp(argv[2], "--child"))
        return child_main(argv[1], argv[3]);
    if (argc != 2)
        return 2;
    alarm(45);
    signal(SIGPIPE, SIG_IGN); /* a failed child should report a test failure */
    passthrough_case(argv[1], "inactive");
    passthrough_case(argv[1], "before-present");
    idle_case(argv[1], "sleep-stall");
    idle_case(argv[1], "poll-idle");
    poll_semantics_case(argv[1]);
    clock_readers_case(argv[1]);
    epipe_case(argv[1]);
    busy_case(argv[1], 0);
    busy_case(argv[1], 1);
    busy_case(argv[1], 2);
    long_sleep_case(argv[1]);
    blocking_poll_case(argv[1], 0);
    blocking_poll_case(argv[1], 1);
    interrupt_case(argv[1]);
    printf(fails ? "shim idle test: %d failed\n" : "shim idle test: ok\n", fails);
    return fails != 0;
}
