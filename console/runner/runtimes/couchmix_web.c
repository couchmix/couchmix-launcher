/*
 * couchmix-web: Phase 2 sandboxed ARM64 HTML5/WebGL runner (docs/MILESTONE_022.md).
 *
 * Architecture:
 *   1. Starts an in-jail loopback-only HTTP server on 127.0.0.1:<ephemeral>
 *      serving /app/payload/ read-only with COOP/COEP headers (so ES modules,
 *      WASM, and Godot 4 SharedArrayBuffer web exports work offline inside
 *      bwrap's private --unshare-net namespace).
 *   2. Uses WPE WebKit (libwpewebkit-2.0 + wpebackend-fdo-1.0) rendering
 *      exported EGL/DMA-BUF frames onto a Couchmix-owned SDL2/EGL surface so
 *      couchmix-shim.so observes frames, cooperative pause, and PulseAudio fade.
 *   3. Stores persistent website data (localStorage, IndexedDB, CacheStorage)
 *      inside /save/webdata so saves are profile-isolated and bounded by
 *      save.max_bytes.
 *   4. Injects an optional allowlisted controller-to-key preset (--keymap) and
 *      first-press WebAudio AudioContext unlock for couch play.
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
#include <unistd.h>

#ifdef HAVE_WPE_WEBKIT
#include <SDL.h>
#include <SDL_egl.h>
#include <GLES2/gl2.h>
#include <GLES2/gl2ext.h>
#include <wpe/webkit.h>
#include <wpe/fdo.h>
#include <wpe/fdo-egl.h>

typedef struct {
    struct wpe_view_backend_exportable_fdo *exportable;
    struct wpe_fdo_egl_exported_image *pending_img;
    struct wpe_fdo_egl_exported_image *bound_img;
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
#endif

static volatile sig_atomic_t g_quit = 0;
static char g_root_dir[PATH_MAX] = "/app/payload";
static int g_listen_fd = -1;

static void on_signal(int sig) {
    (void)sig;
    g_quit = 1;
}

static bool valid_keymap(const char *km) {
    if (!km || !*km) return true;
    static const char *ALLOWED[] = {"none", "arrows-zx", "arrows-space", "wasd-space", "wasd-jk", NULL};
    for (int i = 0; ALLOWED[i]; i++) {
        if (strcmp(km, ALLOWED[i]) == 0) return true;
    }
    return false;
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

/* Serve one loopback HTTP/1.1 GET request strictly from g_root_dir (no symlinks, no ..). */
static void handle_client(int cfd) {
    char req[4096];
    ssize_t n = recv(cfd, req, sizeof(req) - 1, 0);
    if (n <= 0) {
        close(cfd);
        return;
    }
    req[n] = '\0';
    char method[16] = {0}, raw_path[2048] = {0};
    if (sscanf(req, "%15s %2047s", method, raw_path) != 2 ||
        (strcmp(method, "GET") != 0 && strcmp(method, "HEAD") != 0)) {
        const char *bad = "HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
        (void)write(cfd, bad, strlen(bad));
        close(cfd);
        return;
    }

    char *q = strchr(raw_path, '?');
    if (q) *q = '\0';
    const char *rel = raw_path[0] == '/' ? raw_path + 1 : raw_path;
    if (*rel == '\0') rel = "index.html";
    if (strstr(rel, "..") != NULL || strchr(rel, '\\') != NULL) {
        const char *forb = "HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
        (void)write(cfd, forb, strlen(forb));
        close(cfd);
        return;
    }

    char full[PATH_MAX];
    if (snprintf(full, sizeof(full), "%s/%s", g_root_dir, rel) >= (int)sizeof(full)) {
        close(cfd);
        return;
    }
    int fd = open(full, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        if (fd >= 0) close(fd);
        const char *nf = "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
        (void)write(cfd, nf, strlen(nf));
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
        mime_for(full), (long long)st.st_size
    );
    (void)write(cfd, hdr, (size_t)hlen);
    if (strcmp(method, "GET") == 0) {
        char buf[65536];
        ssize_t r;
        while ((r = read(fd, buf, sizeof(buf))) > 0) {
            ssize_t off = 0;
            while (off < r) {
                ssize_t w = write(cfd, buf + off, (size_t)(r - off));
                if (w <= 0) goto done;
                off += w;
            }
        }
    }
done:
    close(fd);
    close(cfd);
}

static void *http_server_thread(void *arg) {
    (void)arg;
    while (!g_quit && g_listen_fd >= 0) {
        int cfd = accept4(g_listen_fd, NULL, NULL, SOCK_CLOEXEC);
        if (cfd < 0) {
            if (errno == EINTR) continue;
            break;
        }
        handle_client(cfd);
    }
    return NULL;
}

static int start_loopback_server(uint16_t *out_port) {
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = 0;
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0 || listen(fd, 16) != 0) {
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

    if (!self_test_http && (strncmp(root, "/app/payload", 12) != 0 || strstr(root, "..") != NULL ||
                            strncmp(entry, "/app/payload/", 13) != 0 || strstr(entry, "..") != NULL)) {
        fprintf(stderr, "couchmix-web: refused path outside /app/payload\n");
        return 2;
    }
    if (!valid_keymap(keymap)) {
        fprintf(stderr, "couchmix-web: unsupported keymap %s\n", keymap);
        return 2;
    }
    if (snprintf(g_root_dir, sizeof(g_root_dir), "%s", root) >= (int)sizeof(g_root_dir)) return 2;

    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);

    uint16_t port = 0;
    if (start_loopback_server(&port) != 0) {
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
    };
    glst.exportable = wpe_view_backend_exportable_fdo_egl_create(&egl_client, &glst, (uint32_t)win_w, (uint32_t)win_h);
    WebKitWebViewBackend *backend = webkit_web_view_backend_new(
        wpe_view_backend_exportable_fdo_get_view_backend(glst.exportable),
        (GDestroyNotify)wpe_view_backend_exportable_fdo_destroy,
        glst.exportable);

    WebKitNetworkSession *net = webkit_network_session_new("/save/webdata", "/tmp/.cache/web");
    WebKitUserContentManager *ucm = webkit_user_content_manager_new();
    const char *audio_unlock_js =
        "(function(){"
        "  const origAC = window.AudioContext || window.webkitAudioContext;"
        "  const ctxs = [];"
        "  if (origAC) {"
        "    const Wrapped = function(...a){ const c = new origAC(...a); ctxs.push(c); return c; };"
        "    Wrapped.prototype = origAC.prototype;"
        "    window.AudioContext = Wrapped; window.webkitAudioContext = Wrapped;"
        "  }"
        "  setInterval(function(){"
        "    const pads = navigator.getGamepads ? navigator.getGamepads() : [];"
        "    for (const p of pads) {"
        "      if (p && p.buttons && p.buttons.some(b => b && b.pressed)) {"
        "        for (const c of ctxs) { if (c.state === 'suspended') c.resume().catch(()=>{}); }"
        "      }"
        "    }"
        "  }, 100);"
        "})();";
    WebKitUserScript *script = webkit_user_script_new(
        audio_unlock_js, WEBKIT_USER_CONTENT_INJECT_ALL_FRAMES,
        WEBKIT_USER_SCRIPT_INJECT_AT_DOCUMENT_START, NULL, NULL);
    webkit_user_content_manager_add_script(ucm, script);
    webkit_user_script_unref(script);

    if (strcmp(keymap, "none") != 0) {
        char km_js[2048];
        const char *up = (strncmp(keymap, "wasd", 4) == 0) ? "KeyW" : "ArrowUp";
        const char *dn = (strncmp(keymap, "wasd", 4) == 0) ? "KeyS" : "ArrowDown";
        const char *lt = (strncmp(keymap, "wasd", 4) == 0) ? "KeyA" : "ArrowLeft";
        const char *rt = (strncmp(keymap, "wasd", 4) == 0) ? "KeyD" : "ArrowRight";
        const char *a  = (strstr(keymap, "space") != NULL) ? "Space" : (strstr(keymap, "jk") != NULL ? "KeyJ" : "KeyZ");
        const char *b  = (strstr(keymap, "jk") != NULL) ? "KeyK" : "KeyX";
        snprintf(km_js, sizeof(km_js),
            "(function(){const M={12:'%s',13:'%s',14:'%s',15:'%s',0:'%s',1:'%s',9:'Enter'};"
            "const prev={};setInterval(()=>{const p=(navigator.getGamepads&&navigator.getGamepads()[0])||null;"
            "if(!p)return;for(const [bi,code] of Object.entries(M)){const on=!!(p.buttons[+bi]&&p.buttons[+bi].pressed);"
            "if(on!==!!prev[bi]){prev[bi]=on;window.dispatchEvent(new KeyboardEvent(on?'keydown':'keyup',{code,key:code,bubbles:true}));}}"
            "},16);})();", up, dn, lt, rt, a, b);
        WebKitUserScript *kscript = webkit_user_script_new(
            km_js, WEBKIT_USER_CONTENT_INJECT_ALL_FRAMES,
            WEBKIT_USER_SCRIPT_INJECT_AT_DOCUMENT_START, NULL, NULL);
        webkit_user_content_manager_add_script(ucm, kscript);
        webkit_user_script_unref(kscript);
    }

    WebKitWebView *view = WEBKIT_WEB_VIEW(g_object_new(
        WEBKIT_TYPE_WEB_VIEW,
        "backend", backend,
        "network-session", net,
        "user-content-manager", ucm,
        NULL));
    WebKitSettings *settings = webkit_web_view_get_settings(view);
    webkit_settings_set_enable_webgl(settings, TRUE);
    webkit_settings_set_enable_webaudio(settings, TRUE);
    webkit_settings_set_media_playback_requires_user_gesture(settings, FALSE);

    char url[256];
    snprintf(url, sizeof(url), "http://127.0.0.1:%u/index.html", port);
    webkit_web_view_load_uri(view, url);

    static const GLfloat quad_pos[8] = {-1.0f, -1.0f, 1.0f, -1.0f, -1.0f, 1.0f, 1.0f, 1.0f};
    static const GLfloat quad_uv[8]  = {0.0f, 1.0f, 1.0f, 1.0f, 0.0f, 0.0f, 1.0f, 0.0f};

    while (!g_quit) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev)) {
            if (ev.type == SDL_QUIT) g_quit = 1;
        }
        while (g_main_context_iteration(NULL, FALSE)) {}

        if (glst.pending_img && glst.glEGLImageTargetTexture2DOES) {
            if (glst.bound_img) {
                wpe_view_backend_exportable_fdo_egl_dispatch_release_exported_image(glst.exportable, glst.bound_img);
            }
            glst.bound_img = glst.pending_img;
            glst.pending_img = NULL;
            EGLImageKHR egl_img = wpe_fdo_egl_exported_image_get_egl_image(glst.bound_img);
            glBindTexture(GL_TEXTURE_2D, glst.tex);
            glst.glEGLImageTargetTexture2DOES(GL_TEXTURE_2D, (GLeglImageOES)egl_img);
        }

        SDL_GL_GetDrawableSize(win, &win_w, &win_h);
        glViewport(0, 0, win_w, win_h);
        glClearColor(0.0f, 0.0f, 0.0f, 1.0f);
        glClear(GL_COLOR_BUFFER_BIT);
        if (glst.bound_img) {
            glUseProgram(glst.prog);
            glActiveTexture(GL_TEXTURE0);
            glBindTexture(GL_TEXTURE_2D, glst.tex);
            glEnableVertexAttribArray(0);
            glEnableVertexAttribArray(1);
            glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, quad_pos);
            glVertexAttribPointer(1, 2, GL_FLOAT, GL_FALSE, 0, quad_uv);
            glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);
        }
        SDL_GL_SwapWindow(win);
        if (glst.bound_img) {
            wpe_view_backend_exportable_fdo_dispatch_frame_complete(glst.exportable);
        }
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
    return 0;
#else
    fprintf(stderr, "couchmix-web: built without WPE WebKit (install libwpewebkit-2.0-dev libwpebackend-fdo-1.0-dev)\n");
    return 127;
#endif
}
