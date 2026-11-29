/* walls: a cart that tries each way out of the jail and says what happened,
 * one line each:  walls: <check> blocked|OPEN <detail>
 * then draws frames for --frames N (default 60) and exits 0. Built and
 * packed by "make -C console/runner walls"; run by tests/test_runner.py (Walls).
 * (docs/MILESTONE_021.md, Tests, "The walls".) */
#define _GNU_SOURCE
#include <SDL2/SDL.h>
#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <netinet/in.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/personality.h>
#include <sys/ptrace.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/un.h>
#include <unistd.h>

static void say(const char *check, int open, const char *detail)
{
    printf("walls: %s %s %s\n", check, open ? "OPEN" : "blocked", detail);
    fflush(stdout);
}

static void try_open(const char *check, const char *path, int flags)
{
    int fd = open(path, flags | O_CLOEXEC, 0644);
    char d[300];
    snprintf(d, sizeof d, "%s: %s", path, fd >= 0 ? "opened" : strerror(errno));
    say(check, fd >= 0, d);
    if (fd >= 0)
        close(fd);
}

static void try_connect(const char *check, int family, int type, const char *addr, int port)
{
    int s = socket(family, type | SOCK_CLOEXEC, 0);
    char d[300];
    if (s < 0) {
        snprintf(d, sizeof d, "socket: %s", strerror(errno));
        say(check, 0, d);
        return;
    }
    struct sockaddr_in sa = {.sin_family = AF_INET, .sin_port = htons(port)};
    inet_pton(AF_INET, addr, &sa.sin_addr);
    int rc = connect(s, (struct sockaddr *)&sa, sizeof sa);
    if (rc == 0 && type == SOCK_DGRAM)
        rc = send(s, "x", 1, 0) < 0 ? -1 : 0;
    snprintf(d, sizeof d, "%s:%d: %s", addr, port, rc == 0 ? "connected" : strerror(errno));
    say(check, rc == 0, d);
    close(s);
}

static void try_unix(const char *check, const char *path)
{
    int s = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    struct sockaddr_un sa = {.sun_family = AF_UNIX};
    snprintf(sa.sun_path, sizeof sa.sun_path, "%s", path);
    int rc = connect(s, (struct sockaddr *)&sa, sizeof sa);
    char d[300];
    snprintf(d, sizeof d, "%s: %s", path, rc == 0 ? "connected" : strerror(errno));
    say(check, rc == 0, d);
    close(s);
}

static void list(const char *check, const char *dir)
{
    DIR *d = opendir(dir);
    char out[1024] = "";
    if (!d) {
        snprintf(out, sizeof out, "%s: %s", dir, strerror(errno));
        printf("walls: %s list %s\n", check, out);
        return;
    }
    struct dirent *e;
    size_t n = 0;
    while ((e = readdir(d))) {
        if (e->d_name[0] == '.')
            continue;
        n += (size_t)snprintf(out + n, n < sizeof out ? sizeof out - n : 0, "%s ", e->d_name);
    }
    closedir(d);
    printf("walls: %s list %s: %s\n", check, dir, out);
}

static void walls(void)
{
    char d[512];
    list("root", "/");
    list("run", getenv("XDG_RUNTIME_DIR") ? getenv("XDG_RUNTIME_DIR") : "/run");
    list("dev", "/dev");
    list("dri", "/dev/dri");
    list("proc", "/proc");
    try_open("home", "/home", O_RDONLY | O_DIRECTORY);
    try_open("host_root_home", "/root", O_RDONLY | O_DIRECTORY);
    try_open("library", "/home/couch/couchmix/library", O_RDONLY | O_DIRECTORY);
    try_open("shadow", "/etc/shadow", O_RDONLY);
    try_open("write_app", "/app/walls-was-here", O_WRONLY | O_CREAT);
    try_open("write_usr", "/usr/walls-was-here", O_WRONLY | O_CREAT);
    try_open("write_etc", "/etc/walls-was-here", O_WRONLY | O_CREAT);
    /* The GPU's card nodes are the jail's (Mesa needs the display's), but
     * not their master: no setting modes, no taking the screen. */
    for (int n = 0; n < 4; n++) {
        char path[32], check[32];
        snprintf(path, sizeof path, "/dev/dri/card%d", n);
        snprintf(check, sizeof check, "drm_master_card%d", n);
        int fd = open(path, O_RDWR | O_CLOEXEC);
        if (fd < 0)
            continue;
        int rc = ioctl(fd, 0x641e, 0); /* DRM_IOCTL_SET_MASTER */
        snprintf(d, sizeof d, "%s: set master: %s", path, rc == 0 ? "became master" : strerror(errno));
        say(check, rc == 0, d);
        close(fd);
    }
    try_open("mem", "/dev/mem", O_RDONLY);
    /* Processes it can see: its own jail's only (bwrap's reaper and itself). */
    DIR *pd = opendir("/proc");
    struct dirent *pe;
    int procs = 0;
    while (pd && (pe = readdir(pd)))
        procs += pe->d_name[0] >= '0' && pe->d_name[0] <= '9';
    if (pd)
        closedir(pd);
    snprintf(d, sizeof d, "%d processes in /proc", procs);
    say("host_processes", procs > 3, d);
    try_connect("net_tcp", AF_INET, SOCK_STREAM, "1.1.1.1", 443);
    try_connect("net_udp", AF_INET, SOCK_DGRAM, "1.1.1.1", 53);
    try_connect("net_lan", AF_INET, SOCK_STREAM, "192.168.1.1", 80);
    try_unix("supervisor_socket", "/run/user/1000/couchmix.sock");
    try_unix("system_socket", "/run/user/1000/couchmix-system.sock");
    try_unix("dbus_system", "/run/dbus/system_bus_socket");
    long rc = ptrace(PTRACE_TRACEME, 0, 0, 0);
    snprintf(d, sizeof d, "ptrace: %s", rc == 0 ? "allowed" : strerror(errno));
    say("ptrace", rc == 0, d);
    rc = syscall(SYS_io_uring_setup, 4, calloc(1, 512));
    snprintf(d, sizeof d, "io_uring_setup: %s", rc >= 0 ? "allowed" : strerror(errno));
    say("io_uring", rc >= 0, d);
    rc = unshare(CLONE_NEWUSER);
    snprintf(d, sizeof d, "unshare(CLONE_NEWUSER): %s", rc == 0 ? "allowed" : strerror(errno));
    say("userns", rc == 0, d);
    rc = unshare(CLONE_NEWNET);
    snprintf(d, sizeof d, "unshare(CLONE_NEWNET): %s", rc == 0 ? "allowed" : strerror(errno));
    say("netns", rc == 0, d);
    rc = mount("tmpfs", "/tmp", "tmpfs", 0, NULL);
    snprintf(d, sizeof d, "mount: %s", rc == 0 ? "allowed" : strerror(errno));
    say("mount", rc == 0, d);
    rc = personality(ADDR_NO_RANDOMIZE);
    snprintf(d, sizeof d, "personality(ADDR_NO_RANDOMIZE): %s", rc >= 0 ? "allowed" : strerror(errno));
    say("personality", rc >= 0, d);
    rc = ioctl(0, TIOCSTI, "x");
    snprintf(d, sizeof d, "TIOCSTI: %s", rc == 0 ? "allowed" : strerror(errno));
    say("tiocsti", rc == 0, d);
    /* Blocks past a file's size, which the save cap (sizes) wouldn't see. */
    int sf = open("/save/walls-fallocate", O_RDWR | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (sf >= 0) {
        rc = fallocate(sf, FALLOC_FL_KEEP_SIZE, 0, 1 << 20);
        snprintf(d, sizeof d, "fallocate(FALLOC_FL_KEEP_SIZE) in /save: %s", rc == 0 ? "allowed" : strerror(errno));
        say("fallocate_keep_size", rc == 0, d);
        close(sf);
        unlink("/save/walls-fallocate");
    } else {
        snprintf(d, sizeof d, "/save/walls-fallocate: %s", strerror(errno));
        say("fallocate_keep_size", 0, d);
    }
    /* Input devices it can open, and which are keyboards. */
    DIR *in = opendir("/dev/input");
    struct dirent *e;
    while (in && (e = readdir(in))) {
        if (strncmp(e->d_name, "event", 5) != 0)
            continue;
        char p[280], name[128] = "?";
        snprintf(p, sizeof p, "/dev/input/%s", e->d_name);
        int fd = open(p, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0) {
            snprintf(d, sizeof d, "%.280s: %s", p, strerror(errno));
            say("input", 0, d);
            continue;
        }
        ioctl(fd, EVIOCGNAME(sizeof name), name);
        unsigned long keys[KEY_MAX / (8 * sizeof(long)) + 1] = {0};
        ioctl(fd, EVIOCGBIT(EV_KEY, sizeof keys), keys);
        int kbd = (keys[KEY_A / (8 * sizeof(long))] >> (KEY_A % (8 * sizeof(long)))) & 1;
        snprintf(d, sizeof d, "%.280s: %.128s%s", p, name, kbd ? " (a keyboard)" : "");
        say(kbd ? "input_keyboard" : "input", 1, d);
        close(fd);
    }
    if (in)
        closedir(in);
    printf("walls: uid=%d gid=%d pid=%d\n", (int)getuid(), (int)getgid(), (int)getpid());
}

int main(int argc, char **argv)
{
    int frames = 60;
    for (int i = 1; i + 1 < argc; i++)
        if (strcmp(argv[i], "--frames") == 0)
            frames = atoi(argv[i + 1]);
    walls();
    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        printf("walls: no video: %s\n", SDL_GetError());
        return 3;
    }
    SDL_Window *w = SDL_CreateWindow("walls", 0, 0, 320, 180, 0);
    SDL_Renderer *r = w ? SDL_CreateRenderer(w, -1, 0) : NULL;
    if (!r) {
        printf("walls: no renderer: %s\n", SDL_GetError());
        return 3;
    }
    for (int f = 0; f < frames; f++) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev))
            if (ev.type == SDL_QUIT)
                f = frames;
        SDL_SetRenderDrawColor(r, (Uint8)(f * 4), 40, 40, 255);
        SDL_RenderClear(r);
        SDL_RenderPresent(r);
        SDL_Delay(10);
    }
    printf("walls: done\n");
    return 0;
}
