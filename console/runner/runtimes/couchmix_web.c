/*
 * couchmix-web: Phase 2 sandboxed ARM64 HTML5/WebGL runner (docs/MILESTONE_022.md).
 *
 * Architecture:
 *   1. Starts an in-jail loopback-only HTTP server on 127.0.0.1:18421
 *      serving /app/payload/ read-only with COOP/COEP/CSP headers, SIGPIPE
 *      protection (MSG_NOSIGNAL), socket timeouts, concurrent client threads,
 *      and percent-decoding + traversal/symlink refusal.
 *   2. Uses WPE WebKit (libwpewebkit-2.0 + wpebackend-fdo-1.0) rendering
 *      exported EGL or shared-memory frames onto a Couchmix-owned SDL2/EGL surface so
 *      couchmix-shim.so observes frames, cooperative pause, and PulseAudio fade.
 *   3. Bridges SDL2 GameController state from /dev/couchmix-pads into both:
 *        - W3C navigator.getGamepads() inside the udev-less bwrap jail, and
 *        - Real WPE keyboard events (wpe_view_backend_dispatch_keyboard_event)
 *          for allowlisted --keymap presets, plus first-press WebAudio unlock.
 *   4. Stores persistent website data inside /save/webdata (profile-isolated
 *      and bounded by save.max_bytes).
 */

#define _GNU_SOURCE
#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <netinet/in.h>
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <unistd.h>

#ifdef HAVE_WPE_WEBKIT
#include <SDL.h>
#include <SDL_egl.h>
#include <GLES2/gl2.h>
#include <GLES2/gl2ext.h>
#include <wpe/webkit.h>
#include <wpe/fdo.h>
#include <wpe/fdo-egl.h>
#include <wayland-server.h>

typedef struct {
    struct wpe_view_backend_exportable_fdo *exportable;
    struct wpe_fdo_egl_exported_image *pending_img;
    struct wpe_fdo_egl_exported_image *bound_img;
    bool shm_frame;
    GLuint tex;
    GLuint prog;
    PFNGLEGLIMAGETARGETTEXTURE2DOESPROC glEGLImageTargetTexture2DOES;
} WpeGlState;

static void on_export_egl_image(void *data, struct wpe_fdo_egl_exported_image *img) {
    WpeGlState *st = (WpeGlState *)data;
    if (st->pending_img) {
        wpe_view_backend_exportable_fdo_egl_dispatch_release_exported_image(st->exportable, st->pending_img);
    }
    st->pending_img = img;
}

/* WPE can export wl_shm frames on software and headless compositors. */
static void on_export_shm(void *data, struct wpe_fdo_shm_exported_buffer *exported) {
    WpeGlState *st = data;
    struct wl_shm_buffer *buf = wpe_fdo_shm_exported_buffer_get_shm_buffer(exported);
    int width = wl_shm_buffer_get_width(buf), height = wl_shm_buffer_get_height(buf);
    int stride = wl_shm_buffer_get_stride(buf);
    uint32_t format = wl_shm_buffer_get_format(buf);
    if (width > 0 && height > 0 && (format == WL_SHM_FORMAT_ARGB8888 || format == WL_SHM_FORMAT_XRGB8888)) {
        wl_shm_buffer_begin_access(buf);
        glBindTexture(GL_TEXTURE_2D, st->tex);
        const unsigned char *pixels = wl_shm_buffer_get_data(buf);
        glTexImage2D(GL_TEXTURE_2D, 0, GL_BGRA_EXT, width, height, 0, GL_BGRA_EXT,
                     GL_UNSIGNED_BYTE, stride == width * 4 ? pixels : NULL);
        if (stride != width * 4) {
            for (int y = 0; y < height; y++)
                glTexSubImage2D(GL_TEXTURE_2D, 0, 0, y, width, 1, GL_BGRA_EXT,
                                GL_UNSIGNED_BYTE, pixels + (size_t)y * stride);
        }
        wl_shm_buffer_end_access(buf);
        st->shm_frame = true;
    }
    wpe_view_backend_exportable_fdo_egl_dispatch_release_shm_exported_buffer(st->exportable, exported);
}

static GLuint compile_shader(GLenum type, const char *src) {
    GLuint s = glCreateShader(type);
    glShaderSource(s, 1, &src, NULL);
    glCompileShader(s);
    return s;
}

static GLuint make_quad_program(void) {
    const char *vs =
        "attribute vec2 a_pos;"
        "attribute vec2 a_uv;"
        "varying vec2 v_uv;"
        "void main(){ v_uv = a_uv; gl_Position = vec4(a_pos, 0.0, 1.0); }";
    const char *fs =
        "precision mediump float;"
        "uniform sampler2D u_tex;"
        "varying vec2 v_uv;"
        "void main(){ gl_FragColor = texture2D(u_tex, v_uv); }";
    GLuint p = glCreateProgram();
    GLuint v = compile_shader(GL_VERTEX_SHADER, vs);
    GLuint f = compile_shader(GL_FRAGMENT_SHADER, fs);
    glAttachShader(p, v);
    glAttachShader(p, f);
    glBindAttribLocation(p, 0, "a_pos");
    glBindAttribLocation(p, 1, "a_uv");
    glLinkProgram(p);
    glDeleteShader(v);
    glDeleteShader(f);
    return p;
}

/* XKB keysyms and Linux evdev keycodes for allowlisted --keymap presets. */
typedef struct {
    uint32_t key_code;  /* XKB keysym */
    uint32_t hw_code;   /* evdev keycode + 8 */
} KeySpec;

typedef struct {
    KeySpec up, down, left, right, a, b, start;
} KeymapKeys;

static KeymapKeys keymap_for(const char *km) {
    bool wasd = km && strncmp(km, "wasd", 4) == 0;
    bool space = km && strstr(km, "space") != NULL;
    bool jk = km && strstr(km, "jk") != NULL;
    KeymapKeys m;
    m.up    = wasd ? (KeySpec){0x0077, 17 + 8} : (KeySpec){0xff52, 103 + 8};
    m.down  = wasd ? (KeySpec){0x0073, 31 + 8} : (KeySpec){0xff54, 108 + 8};
    m.left  = wasd ? (KeySpec){0x0061, 30 + 8} : (KeySpec){0xff51, 105 + 8};
    m.right = wasd ? (KeySpec){0x0064, 32 + 8} : (KeySpec){0xff53, 106 + 8};
    m.a     = space ? (KeySpec){0x0020, 57 + 8} : (jk ? (KeySpec){0x006a, 36 + 8} : (KeySpec){0x007a, 44 + 8});
    m.b     = jk ? (KeySpec){0x006b, 37 + 8} : (KeySpec){0x0078, 45 + 8};
    m.start = (KeySpec){0xff0d, 28 + 8};
    return m;
}
#endif

static volatile sig_atomic_t g_quit = 0;
static volatile sig_atomic_t g_load_failed = 0;
static volatile sig_atomic_t g_web_crashed = 0;
static volatile sig_atomic_t g_need_pad_resync = 0;
static char g_root_dir[PATH_MAX] = "/app/payload";
static int g_listen_fd = -1;
static pthread_mutex_t g_workers_mu = PTHREAD_MUTEX_INITIALIZER;
static int g_active_workers = 0;
#define MAX_HTTP_WORKERS 24
#define COUCHMIX_WEB_PORT 18421

static void on_signal(int sig) {
    (void)sig;
    g_quit = 1;
    if (g_listen_fd >= 0) shutdown(g_listen_fd, SHUT_RDWR);
}

#ifdef HAVE_WPE_WEBKIT
static gboolean on_load_failed(WebKitWebView *view, WebKitLoadEvent load_event,
                               const gchar *failing_uri, GError *error, gpointer user_data) {
    (void)view; (void)load_event; (void)user_data;
    fprintf(stderr, "couchmix-web: load failed for %s: %s\n",
            failing_uri ? failing_uri : "(null)",
            error && error->message ? error->message : "unknown error");
    g_load_failed = 1;
    g_quit = 1;
    return TRUE;
}

static void on_web_process_terminated(WebKitWebView *view,
                                      WebKitWebProcessTerminationReason reason,
                                      gpointer user_data) {
    (void)view; (void)user_data;
    fprintf(stderr, "couchmix-web: web process terminated (reason=%d)\n", (int)reason);
    g_web_crashed = 1;
    g_quit = 1;
}

static void on_load_changed(WebKitWebView *view, WebKitLoadEvent load_event, gpointer user_data) {
    (void)view; (void)user_data;
    if (load_event == WEBKIT_LOAD_FINISHED) {
        g_need_pad_resync = 1;
    }
}
#endif

static bool valid_keymap(const char *km) {
    if (!km || !*km) return true;
    static const char *ALLOWED[] = {"none", "arrows-zx", "arrows-space", "wasd-space", "wasd-jk", NULL};
    for (int i = 0; ALLOWED[i]; i++) {
        if (strcmp(km, ALLOWED[i]) == 0) return true;
    }
    return false;
}

static bool valid_payload_root(const char *root) {
    if (!root || strstr(root, "..") != NULL) return false;
    return strcmp(root, "/app/payload") == 0 || strncmp(root, "/app/payload/", 13) == 0;
}

static bool valid_payload_entry(const char *entry) {
    if (!entry || strncmp(entry, "/app/payload/", 13) != 0) return false;
    if (strstr(entry, "..") != NULL || strchr(entry, '\\') != NULL) return false;
    return strlen(entry) > 13 && strlen(entry) < PATH_MAX;
}

static int hex_val(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return 10 + (c - 'a');
    if (c >= 'A' && c <= 'F') return 10 + (c - 'A');
    return -1;
}

/* Decode %XX escapes into dst. Rejects NUL bytes (%00) and malformed escapes. */
static bool url_decode(const char *src, char *dst, size_t dst_sz) {
    size_t j = 0;
    for (size_t i = 0; src[i] != '\0'; i++) {
        if (j + 1 >= dst_sz) return false;
        if (src[i] == '%') {
            int hi = hex_val(src[i + 1]);
            int lo = (hi >= 0) ? hex_val(src[i + 2]) : -1;
            if (hi < 0 || lo < 0) return false;
            unsigned char ch = (unsigned char)((hi << 4) | lo);
            if (ch == 0) return false;
            dst[j++] = (char)ch;
            i += 2;
        } else {
            dst[j++] = src[i];
        }
    }
    dst[j] = '\0';
    return true;
}

static bool send_all(int fd, const void *buf, size_t len) {
    const char *p = (const char *)buf;
    size_t off = 0;
    while (off < len) {
        ssize_t w = send(fd, p + off, len - off, MSG_NOSIGNAL);
        if (w <= 0) {
            if (w < 0 && errno == EINTR) continue;
            return false;
        }
        off += (size_t)w;
    }
    return true;
}

static const char *mime_for(const char *path) {
    const char *dot = strrchr(path, '.');
    if (!dot) return "application/octet-stream";
    if (strcasecmp(dot, ".html") == 0 || strcasecmp(dot, ".htm") == 0) return "text/html; charset=utf-8";
    if (strcasecmp(dot, ".js") == 0 || strcasecmp(dot, ".mjs") == 0) return "application/javascript; charset=utf-8";
    if (strcasecmp(dot, ".wasm") == 0) return "application/wasm";
    if (strcasecmp(dot, ".css") == 0) return "text/css; charset=utf-8";
    if (strcasecmp(dot, ".json") == 0) return "application/json; charset=utf-8";
    if (strcasecmp(dot, ".png") == 0) return "image/png";
    if (strcasecmp(dot, ".jpg") == 0 || strcasecmp(dot, ".jpeg") == 0) return "image/jpeg";
    if (strcasecmp(dot, ".svg") == 0) return "image/svg+xml";
    if (strcasecmp(dot, ".ogg") == 0) return "audio/ogg";
    if (strcasecmp(dot, ".mp3") == 0) return "audio/mpeg";
    if (strcasecmp(dot, ".wav") == 0) return "audio/wav";
    return "application/octet-stream";
}

/* Open a path strictly component-by-component under g_root_dir with O_NOFOLLOW. */
static int open_safe_rel(const char *rel) {
    int dirfd = open(g_root_dir, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dirfd < 0) return -1;
    char copy[PATH_MAX];
    if (snprintf(copy, sizeof(copy), "%s", rel) >= (int)sizeof(copy)) {
        close(dirfd);
        return -1;
    }
    char *p = copy;
    while (*p) {
        char *slash = strchr(p, '/');
        if (slash) *slash = '\0';
        if (*p == '\0' || strcmp(p, ".") == 0 || strcmp(p, "..") == 0) {
            close(dirfd);
            return -1;
        }
        if (slash) {
            int next = openat(dirfd, p, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
            close(dirfd);
            if (next < 0) return -1;
            dirfd = next;
            p = slash + 1;
        } else {
            int fd = openat(dirfd, p, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
            close(dirfd);
            return fd;
        }
    }
    close(dirfd);
    return -1;
}

/* Serve one loopback HTTP/1.1 GET/HEAD request strictly from g_root_dir. */
static void handle_client(int cfd) {
    struct timeval rtv = { .tv_sec = 5, .tv_usec = 0 };
    struct timeval stv = { .tv_sec = 10, .tv_usec = 0 };
    setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &rtv, sizeof(rtv));
    setsockopt(cfd, SOL_SOCKET, SO_SNDTIMEO, &stv, sizeof(stv));

    char req[8192];
    size_t got = 0;
    while (got + 1 < sizeof(req)) {
        ssize_t n = recv(cfd, req + got, sizeof(req) - 1 - got, 0);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            break;
        }
        got += (size_t)n;
        req[got] = '\0';
        if (strstr(req, "\r\n\r\n") != NULL || strstr(req, "\n\n") != NULL) break;
    }
    if (got == 0) {
        close(cfd);
        return;
    }

    char method[16] = {0}, raw_path[2048] = {0};
    if (sscanf(req, "%15s %2047s", method, raw_path) != 2 ||
        (strcmp(method, "GET") != 0 && strcmp(method, "HEAD") != 0)) {
        const char *bad = "HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
        (void)send_all(cfd, bad, strlen(bad));
        close(cfd);
        return;
    }

    char *q = strchr(raw_path, '?');
    if (q) *q = '\0';
    char decoded[2048];
    if (!url_decode(raw_path, decoded, sizeof(decoded))) {
        const char *bad = "HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
        (void)send_all(cfd, bad, strlen(bad));
        close(cfd);
        return;
    }
    const char *rel = decoded[0] == '/' ? decoded + 1 : decoded;
    if (*rel == '\0') rel = "index.html";
    if (rel[0] == '/' || strstr(rel, "..") != NULL || strchr(rel, '\\') != NULL) {
        const char *forb = "HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
        (void)send_all(cfd, forb, strlen(forb));
        close(cfd);
        return;
    }

    int fd = open_safe_rel(rel);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        if (fd >= 0) close(fd);
        const char *nf = "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
        (void)send_all(cfd, nf, strlen(nf));
        close(cfd);
        return;
    }

    char hdr[1024];
    int hlen = snprintf(
        hdr, sizeof(hdr),
        "HTTP/1.1 200 OK\r\n"
        "Content-Type: %s\r\n"
        "Content-Length: %lld\r\n"
        "Cross-Origin-Opener-Policy: same-origin\r\n"
        "Cross-Origin-Embedder-Policy: require-corp\r\n"
        "Cross-Origin-Resource-Policy: same-origin\r\n"
        "Content-Security-Policy: default-src 'self' 'unsafe-inline' 'unsafe-eval' blob: data: 'wasm-unsafe-eval'; "
        "connect-src 'self' blob: data:\r\n"
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n\r\n",
        mime_for(rel), (long long)st.st_size
    );
    if (send_all(cfd, hdr, (size_t)hlen) && strcmp(method, "GET") == 0) {
        char buf[65536];
        ssize_t r;
        while ((r = read(fd, buf, sizeof(buf))) > 0) {
            if (!send_all(cfd, buf, (size_t)r)) break;
        }
    }
    close(fd);
    close(cfd);
}

static void *client_worker_thread(void *arg) {
    int cfd = (int)(intptr_t)arg;
    handle_client(cfd);
    pthread_mutex_lock(&g_workers_mu);
    g_active_workers--;
    pthread_mutex_unlock(&g_workers_mu);
    return NULL;
}

static void *http_server_thread(void *arg) {
    (void)arg;
    while (!g_quit && g_listen_fd >= 0) {
        int cfd = accept4(g_listen_fd, NULL, NULL, SOCK_CLOEXEC);
        if (cfd < 0) {
            if (errno == EINTR) continue;
            break;
        }
        pthread_mutex_lock(&g_workers_mu);
        bool can_spawn = g_active_workers < MAX_HTTP_WORKERS;
        if (can_spawn) g_active_workers++;
        pthread_mutex_unlock(&g_workers_mu);
        if (can_spawn) {
            pthread_t th;
            if (pthread_create(&th, NULL, client_worker_thread, (void *)(intptr_t)cfd) == 0) {
                pthread_detach(th);
            } else {
                pthread_mutex_lock(&g_workers_mu);
                g_active_workers--;
                pthread_mutex_unlock(&g_workers_mu);
                handle_client(cfd);
            }
        } else {
            const char *busy = "HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
            (void)send_all(cfd, busy, strlen(busy));
            close(cfd);
        }
    }
    return NULL;
}

static int start_loopback_server(uint16_t preferred_port, uint16_t *out_port) {
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons(preferred_port);
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        return -1;
    }
    if (listen(fd, 32) != 0) {
        close(fd);
        return -1;
    }
    socklen_t len = sizeof(addr);
    if (getsockname(fd, (struct sockaddr *)&addr, &len) != 0) {
        close(fd);
        return -1;
    }
    *out_port = ntohs(addr.sin_port);
    g_listen_fd = fd;
    pthread_t th;
    if (pthread_create(&th, NULL, http_server_thread, NULL) != 0) {
        close(fd);
        g_listen_fd = -1;
        return -1;
    }
    pthread_detach(th);
    return 0;
}

int main(int argc, char **argv) {
    const char *root = "/app/payload";
    const char *entry = "/app/payload/index.html";
    const char *keymap = "none";
    bool self_test_http = false;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--root") == 0 && i + 1 < argc) {
            root = argv[++i];
        } else if (strcmp(argv[i], "--entry") == 0 && i + 1 < argc) {
            entry = argv[++i];
        } else if (strcmp(argv[i], "--keymap") == 0 && i + 1 < argc) {
            keymap = argv[++i];
        } else if (strcmp(argv[i], "--serve-once") == 0) {
            self_test_http = true;
        } else {
            fprintf(stderr, "couchmix-web: unknown argument %s\n", argv[i]);
            return 2;
        }
    }

    if (!self_test_http && (!valid_payload_root(root) || !valid_payload_entry(entry))) {
        fprintf(stderr, "couchmix-web: refused path outside /app/payload\n");
        return 2;
    }
    if (!valid_keymap(keymap)) {
        fprintf(stderr, "couchmix-web: unsupported keymap %s\n", keymap);
        return 2;
    }
    if (snprintf(g_root_dir, sizeof(g_root_dir), "%s", root) >= (int)sizeof(g_root_dir)) return 2;

    signal(SIGPIPE, SIG_IGN);
    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);

    uint16_t port = 0;
    uint16_t preferred_port = self_test_http ? 0 : COUCHMIX_WEB_PORT;
    if (start_loopback_server(preferred_port, &port) != 0) {
        perror("couchmix-web: loopback HTTP server");
        return 1;
    }
    if (self_test_http) {
        printf("PORT=%u\n", port);
        fflush(stdout);
        while (!g_quit) usleep(20000);
        return 0;
    }

#ifdef HAVE_WPE_WEBKIT
    /* Couchmix's outer bwrap + seccomp + --unshare-net is the sandbox
     * (with --disable-userns), so disable WPE WebKit's nested inner bwrap. */
    setenv("WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS", "1", 1);
    setenv("XDG_DATA_HOME", "/save/webdata", 1);
    setenv("XDG_CONFIG_HOME", "/save/webdata", 1);
    mkdir("/save/webdata", 0755);

    if (SDL_Init(SDL_INIT_VIDEO | SDL_INIT_GAMECONTROLLER) != 0) {
        fprintf(stderr, "couchmix-web: SDL_Init failed: %s\n", SDL_GetError());
        return 1;
    }
    SDL_GL_SetAttribute(SDL_GL_CONTEXT_PROFILE_MASK, SDL_GL_CONTEXT_PROFILE_ES);
    SDL_GL_SetAttribute(SDL_GL_CONTEXT_MAJOR_VERSION, 2);
    SDL_GL_SetAttribute(SDL_GL_CONTEXT_MINOR_VERSION, 0);
    Uint32 wflags = SDL_WINDOW_OPENGL | SDL_WINDOW_SHOWN;
    if (getenv("COUCHMIX_FULLSCREEN")) wflags |= SDL_WINDOW_FULLSCREEN_DESKTOP;
    SDL_Window *win = SDL_CreateWindow("Couchmix", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED, 1920, 1080, wflags);
    SDL_GLContext gl = win ? SDL_GL_CreateContext(win) : NULL;
    if (!win || !gl) {
        fprintf(stderr, "couchmix-web: failed to create EGL window: %s\n", SDL_GetError());
        SDL_Quit();
        return 1;
    }
    SDL_GL_SetSwapInterval(1);
    SDL_ShowCursor(SDL_DISABLE);

    SDL_GameController *pads[4] = {NULL, NULL, NULL, NULL};
    SDL_JoystickID pad_ids[4] = {-1, -1, -1, -1};
    bool pad_published[4] = {false, false, false, false};
    int init_slot = 0;
    for (int i = 0; i < SDL_NumJoysticks() && init_slot < 4; i++) {
        if (SDL_IsGameController(i)) {
            SDL_GameController *gc = SDL_GameControllerOpen(i);
            if (gc) {
                pads[init_slot] = gc;
                pad_ids[init_slot] = SDL_JoystickInstanceID(SDL_GameControllerGetJoystick(gc));
                init_slot++;
            }
        }
    }

    EGLDisplay egl_dpy = eglGetCurrentDisplay();
    wpe_loader_init("libWPEBackend-fdo-1.0.so.1");
    wpe_fdo_initialize_for_egl_display(egl_dpy);

    WpeGlState glst;
    memset(&glst, 0, sizeof(glst));
    glst.glEGLImageTargetTexture2DOES =
        (PFNGLEGLIMAGETARGETTEXTURE2DOESPROC)eglGetProcAddress("glEGLImageTargetTexture2DOES");
    glGenTextures(1, &glst.tex);
    glBindTexture(GL_TEXTURE_2D, glst.tex);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    glst.prog = make_quad_program();

    int win_w = 1920, win_h = 1080;
    SDL_GL_GetDrawableSize(win, &win_w, &win_h);
    static const struct wpe_view_backend_exportable_fdo_egl_client egl_client = {
        .export_fdo_egl_image = on_export_egl_image,
        .export_shm_buffer = on_export_shm,
    };
    glst.exportable = wpe_view_backend_exportable_fdo_egl_create(&egl_client, &glst, (uint32_t)win_w, (uint32_t)win_h);
    struct wpe_view_backend *wpe_backend = wpe_view_backend_exportable_fdo_get_view_backend(glst.exportable);
    WebKitWebViewBackend *backend = webkit_web_view_backend_new(
        wpe_backend,
        (GDestroyNotify)wpe_view_backend_exportable_fdo_destroy,
        glst.exportable);

    WebKitNetworkSession *net = webkit_network_session_new("/save/webdata", "/tmp/.cache/web");
    WebKitUserContentManager *ucm = webkit_user_content_manager_new();

    /* Bridge SDL2 pads into W3C navigator.getGamepads() (udev is unavailable inside bwrap)
     * and unlock WebAudio AudioContext on first pad/key input. */
    const char *bridge_js =
        "(function(){"
        "  const origAC = window.AudioContext || window.webkitAudioContext;"
        "  const ctxs = [];"
        "  if (origAC) {"
        "    const Wrapped = function(...a){ const c = new origAC(...a); ctxs.push(c); return c; };"
        "    Wrapped.prototype = origAC.prototype;"
        "    window.AudioContext = Wrapped; window.webkitAudioContext = Wrapped;"
        "  }"
        "  window.__cmUnlockAudio = function(){"
        "    for (const c of ctxs) { if (c.state === 'suspended') c.resume().catch(()=>{}); }"
        "  };"
        "  const pads = [null, null, null, null];"
        "  window.__cmUpdatePad = function(idx, mask, ax0, ax1, ax2, ax3) {"
        "    if (idx < 0 || idx > 3) return;"
        "    const btns = [];"
        "    for (let i = 0; i < 16; i++) {"
        "      const p = !!(mask & (1 << i));"
        "      btns.push({pressed: p, touched: p, value: p ? 1.0 : 0.0});"
        "    }"
        "    const was = pads[idx];"
        "    pads[idx] = {id: 'Couchmix Gamepad ' + (idx + 1), index: idx, connected: true,"
        "      mapping: 'standard', timestamp: performance.now(), buttons: btns,"
        "      axes: [ax0, ax1, ax2, ax3]};"
        "    if (!was) window.dispatchEvent(new Event('gamepadconnected'));"
        "    if (mask) window.__cmUnlockAudio();"
        "  };"
        "  window.__cmDisconnectPad = function(idx) {"
        "    if (idx < 0 || idx > 3) return;"
        "    if (pads[idx]) {"
        "      pads[idx] = null;"
        "      window.dispatchEvent(new Event('gamepaddisconnected'));"
        "    }"
        "  };"
        "  navigator.getGamepads = function(){ return pads.slice(); };"
        "})();";
    WebKitUserScript *script = webkit_user_script_new(
        bridge_js, WEBKIT_USER_CONTENT_INJECT_ALL_FRAMES,
        WEBKIT_USER_SCRIPT_INJECT_AT_DOCUMENT_START, NULL, NULL);
    webkit_user_content_manager_add_script(ucm, script);
    webkit_user_script_unref(script);

    WebKitWebView *view = WEBKIT_WEB_VIEW(g_object_new(
        WEBKIT_TYPE_WEB_VIEW,
        "backend", backend,
        "network-session", net,
        "user-content-manager", ucm,
        NULL));
    WebKitSettings *settings = webkit_web_view_get_settings(view);
    wpe_view_backend_add_activity_state(wpe_backend, wpe_view_activity_state_visible |
                                        wpe_view_activity_state_focused | wpe_view_activity_state_in_window);
    webkit_settings_set_enable_webgl(settings, TRUE);
    webkit_settings_set_enable_webaudio(settings, TRUE);
    webkit_settings_set_media_playback_requires_user_gesture(settings, FALSE);
    g_signal_connect(view, "load-failed", G_CALLBACK(on_load_failed), NULL);
    g_signal_connect(view, "web-process-terminated", G_CALLBACK(on_web_process_terminated), NULL);
    g_signal_connect(view, "load-changed", G_CALLBACK(on_load_changed), NULL);

    /* Compute relative entry path under root (supports subfolder entries like payload/sub/index.html). */
    const char *entry_rel = "index.html";
    size_t rlen = strlen(root);
    if (strncmp(entry, root, rlen) == 0 && entry[rlen] == '/') {
        entry_rel = entry + rlen + 1;
    } else if (strncmp(entry, "/app/payload/", 13) == 0) {
        entry_rel = entry + 13;
    }
    char url[PATH_MAX + 64];
    snprintf(url, sizeof(url), "http://127.0.0.1:%u/%s", port, entry_rel);
    webkit_web_view_load_uri(view, url);

    bool use_keymap = strcmp(keymap, "none") != 0;
    KeymapKeys km_keys = keymap_for(keymap);
    uint32_t prev_mask[4] = {0, 0, 0, 0};
    int16_t prev_axes[4][4];
    memset(prev_axes, 0, sizeof(prev_axes));
    bool prev_km[7] = {false};

    static const GLfloat quad_pos[8] = {-1.0f, -1.0f, 1.0f, -1.0f, -1.0f, 1.0f, 1.0f, 1.0f};
    static const GLfloat quad_uv[8]  = {0.0f, 1.0f, 1.0f, 1.0f, 0.0f, 0.0f, 1.0f, 0.0f};

    while (!g_quit) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev)) {
            if (ev.type == SDL_QUIT) {
                g_quit = 1;
            } else if (ev.type == SDL_CONTROLLERDEVICEADDED || ev.type == SDL_CONTROLLERDEVICEREMOVED) {
                if (ev.type == SDL_CONTROLLERDEVICEREMOVED) {
                    SDL_JoystickID rid = ev.cdevice.which;
                    for (int i = 0; i < 4; i++) {
                        if (pads[i] && pad_ids[i] == rid) {
                            SDL_GameControllerClose(pads[i]);
                            pads[i] = NULL;
                            pad_ids[i] = -1;
                            prev_mask[i] = 0;
                            memset(prev_axes[i], 0, sizeof(prev_axes[i]));
                            if (pad_published[i]) {
                                pad_published[i] = false;
                                char js[96];
                                snprintf(js, sizeof(js),
                                         "window.__cmDisconnectPad&&window.__cmDisconnectPad(%d);", i);
                                webkit_web_view_evaluate_javascript(view, js, -1, NULL, NULL, NULL, NULL, NULL);
                            }
                            if (i == 0 && use_keymap) {
                                KeySpec specs[7] = {km_keys.up, km_keys.down, km_keys.left, km_keys.right,
                                                    km_keys.a, km_keys.b, km_keys.start};
                                uint32_t ts = (uint32_t)SDL_GetTicks();
                                for (int k = 0; k < 7; k++) {
                                    if (prev_km[k]) {
                                        prev_km[k] = false;
                                        struct wpe_input_keyboard_event kev = {
                                            .time = ts,
                                            .key_code = specs[k].key_code,
                                            .hardware_key_code = specs[k].hw_code,
                                            .pressed = false,
                                            .modifiers = 0,
                                        };
                                        wpe_view_backend_dispatch_keyboard_event(wpe_backend, &kev);
                                    }
                                }
                            }
                        }
                    }
                } else {
                    int idx = ev.cdevice.which;
                    if (SDL_IsGameController(idx)) {
                        SDL_GameController *gc = SDL_GameControllerOpen(idx);
                        if (gc) {
                            SDL_JoystickID jid = SDL_JoystickInstanceID(SDL_GameControllerGetJoystick(gc));
                            bool already = false;
                            for (int i = 0; i < 4; i++) {
                                if (pads[i] && pad_ids[i] == jid) { already = true; break; }
                            }
                            if (already) {
                                SDL_GameControllerClose(gc);
                            } else {
                                int slot = -1;
                                for (int i = 0; i < 4; i++) {
                                    if (!pads[i]) { slot = i; break; }
                                }
                                if (slot >= 0) {
                                    pads[slot] = gc;
                                    pad_ids[slot] = jid;
                                    pad_published[slot] = false;
                                    prev_mask[slot] = 0;
                                    memset(prev_axes[slot], 0, sizeof(prev_axes[slot]));
                                    g_need_pad_resync = 1;
                                } else {
                                    SDL_GameControllerClose(gc);
                                }
                            }
                        }
                    }
                }
            }
        }

        bool resync = g_need_pad_resync != 0;
        if (resync) g_need_pad_resync = 0;

        /* Forward SDL2 GameController state into W3C Gamepad bridge + real WPE keyboard events. */
        static const SDL_GameControllerButton W3C_MAP[16] = {
            SDL_CONTROLLER_BUTTON_A, SDL_CONTROLLER_BUTTON_B,
            SDL_CONTROLLER_BUTTON_X, SDL_CONTROLLER_BUTTON_Y,
            SDL_CONTROLLER_BUTTON_LEFTSHOULDER, SDL_CONTROLLER_BUTTON_RIGHTSHOULDER,
            SDL_CONTROLLER_BUTTON_INVALID, SDL_CONTROLLER_BUTTON_INVALID,
            SDL_CONTROLLER_BUTTON_BACK, SDL_CONTROLLER_BUTTON_START,
            SDL_CONTROLLER_BUTTON_LEFTSTICK, SDL_CONTROLLER_BUTTON_RIGHTSTICK,
            SDL_CONTROLLER_BUTTON_DPAD_UP, SDL_CONTROLLER_BUTTON_DPAD_DOWN,
            SDL_CONTROLLER_BUTTON_DPAD_LEFT, SDL_CONTROLLER_BUTTON_DPAD_RIGHT,
        };
        for (int p = 0; p < 4; p++) {
            if (!pads[p]) continue;
            uint32_t mask = 0;
            for (int b = 0; b < 16; b++) {
                if (W3C_MAP[b] != SDL_CONTROLLER_BUTTON_INVALID && SDL_GameControllerGetButton(pads[p], W3C_MAP[b])) {
                    mask |= (1u << b);
                }
            }
            if (SDL_GameControllerGetAxis(pads[p], SDL_CONTROLLER_AXIS_TRIGGERLEFT) > 8000) mask |= (1u << 6);
            if (SDL_GameControllerGetAxis(pads[p], SDL_CONTROLLER_AXIS_TRIGGERRIGHT) > 8000) mask |= (1u << 7);
            int16_t ax[4] = {
                SDL_GameControllerGetAxis(pads[p], SDL_CONTROLLER_AXIS_LEFTX),
                SDL_GameControllerGetAxis(pads[p], SDL_CONTROLLER_AXIS_LEFTY),
                SDL_GameControllerGetAxis(pads[p], SDL_CONTROLLER_AXIS_RIGHTX),
                SDL_GameControllerGetAxis(pads[p], SDL_CONTROLLER_AXIS_RIGHTY),
            };
            bool changed = resync || !pad_published[p] || (mask != prev_mask[p]);
            for (int a = 0; a < 4; a++) {
                if (abs((int)ax[a] - (int)prev_axes[p][a]) > 2048) changed = true;
            }
            if (changed) {
                prev_mask[p] = mask;
                memcpy(prev_axes[p], ax, sizeof(ax));
                pad_published[p] = true;
                char js[256];
                snprintf(js, sizeof(js),
                         "window.__cmUpdatePad&&window.__cmUpdatePad(%d,%u,%.3f,%.3f,%.3f,%.3f);",
                         p, mask, ax[0] / 32767.0f, ax[1] / 32767.0f, ax[2] / 32767.0f, ax[3] / 32767.0f);
                webkit_web_view_evaluate_javascript(view, js, -1, NULL, NULL, NULL, NULL, NULL);
            }
            if (p == 0 && use_keymap) {
                bool cur[7] = {
                    (mask & (1u << 12)) || ax[1] < -12000,
                    (mask & (1u << 13)) || ax[1] > 12000,
                    (mask & (1u << 14)) || ax[0] < -12000,
                    (mask & (1u << 15)) || ax[0] > 12000,
                    (mask & (1u << 0)) != 0,
                    (mask & (1u << 1)) != 0,
                    (mask & (1u << 9)) != 0,
                };
                KeySpec specs[7] = {km_keys.up, km_keys.down, km_keys.left, km_keys.right,
                                    km_keys.a, km_keys.b, km_keys.start};
                uint32_t ts = (uint32_t)SDL_GetTicks();
                for (int k = 0; k < 7; k++) {
                    if (cur[k] != prev_km[k]) {
                        prev_km[k] = cur[k];
                        struct wpe_input_keyboard_event kev = {
                            .time = ts,
                            .key_code = specs[k].key_code,
                            .hardware_key_code = specs[k].hw_code,
                            .pressed = cur[k],
                            .modifiers = 0,
                        };
                        wpe_view_backend_dispatch_keyboard_event(wpe_backend, &kev);
                    }
                }
            }
        }

        while (g_main_context_iteration(NULL, FALSE)) {}
        if (g_quit) break;

        bool has_new_frame = glst.shm_frame;
        glst.shm_frame = false;
        if (glst.pending_img && glst.glEGLImageTargetTexture2DOES) {
            if (glst.bound_img) {
                wpe_view_backend_exportable_fdo_egl_dispatch_release_exported_image(glst.exportable, glst.bound_img);
            }
            glst.bound_img = glst.pending_img;
            glst.pending_img = NULL;
            EGLImageKHR egl_img = wpe_fdo_egl_exported_image_get_egl_image(glst.bound_img);
            glBindTexture(GL_TEXTURE_2D, glst.tex);
            glst.glEGLImageTargetTexture2DOES(GL_TEXTURE_2D, (GLeglImageOES)egl_img);
            has_new_frame = true;
        }

        /* Only present when WebKit actually exported a new frame so a failed load
         * or dead web process never emits bogus frame heartbeats to the shim. */
        if (has_new_frame) {
            SDL_GL_GetDrawableSize(win, &win_w, &win_h);
            glViewport(0, 0, win_w, win_h);
            glClearColor(0.0f, 0.0f, 0.0f, 1.0f);
            glClear(GL_COLOR_BUFFER_BIT);
            glUseProgram(glst.prog);
            glActiveTexture(GL_TEXTURE0);
            glBindTexture(GL_TEXTURE_2D, glst.tex);
            glEnableVertexAttribArray(0);
            glEnableVertexAttribArray(1);
            glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, quad_pos);
            glVertexAttribPointer(1, 2, GL_FLOAT, GL_FALSE, 0, quad_uv);
            glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);
            SDL_GL_SwapWindow(win);
            wpe_view_backend_exportable_fdo_dispatch_frame_complete(glst.exportable);
        } else {
            usleep(8000);
        }
    }

    for (int i = 0; i < 4; i++) {
        if (pads[i]) SDL_GameControllerClose(pads[i]);
    }
    if (glst.pending_img) {
        wpe_view_backend_exportable_fdo_egl_dispatch_release_exported_image(glst.exportable, glst.pending_img);
    }
    if (glst.bound_img) {
        wpe_view_backend_exportable_fdo_egl_dispatch_release_exported_image(glst.exportable, glst.bound_img);
    }
    glDeleteProgram(glst.prog);
    glDeleteTextures(1, &glst.tex);
    g_object_unref(view);
    g_object_unref(ucm);
    g_object_unref(net);
    SDL_GL_DeleteContext(gl);
    SDL_DestroyWindow(win);
    SDL_Quit();
    return (g_load_failed || g_web_crashed) ? 1 : 0;
#else
    fprintf(stderr, "couchmix-web: built without WPE WebKit (install libwpewebkit-2.0-dev libwpebackend-fdo-1.0-dev)\n");
    return 127;
#endif
}
