/* Drive SDL's public virtual joystick API only after the page observes each event. */
#define _GNU_SOURCE
#include <SDL.h>
#include <dlfcn.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <wpe/webkit.h>

static int device;
static SDL_Joystick *pad;

static void title_changed(WebKitWebView *view, GParamSpec *spec, gpointer data) {
    const char *title = webkit_web_view_get_title(view);
    if (!title) return;
    printf("fixture: %s\n", title);
    fflush(stdout);
    if (!strcmp(title, "fresh")) {
        device = SDL_JoystickAttachVirtual(SDL_JOYSTICK_TYPE_GAMECONTROLLER, 6, 16, 0);
        pad = SDL_JoystickOpen(device);
        if (!pad || SDL_JoystickSetVirtualButton(pad, SDL_CONTROLLER_BUTTON_A, 1)) abort();
    } else if (!strcmp(title, "keydown")) {
        SDL_JoystickClose(pad);
        SDL_JoystickDetachVirtual(device);
    } else if (!strcmp(title, "keyup")) {
        raise(SIGTERM);
    } else if (!strcmp(title, "persisted")) {
        webkit_web_view_terminate_web_process(view);
    }
}

void webkit_web_view_load_uri(WebKitWebView *view, const gchar *uri) {
    void (*load)(WebKitWebView *, const gchar *) = dlsym(RTLD_NEXT, "webkit_web_view_load_uri");
    g_signal_connect(view, "notify::title", G_CALLBACK(title_changed), NULL);
    load(view, uri);
}
