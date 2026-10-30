/* hello_gl: a GL ES 2 triangle, turning a little every frame, presented
 * with SDL_GL_SwapWindow: what a GL game looks like to the console (the
 * bench's GL check, and its perf against probe).
 *
 *   --uncapped    swap without waiting for vsync
 *
 * Lines:
 *   hello_gl: init
 *   hello_gl: GL VERSION on RENDERER
 *   hello_gl: alive frame=N      every 60 frames
 *   hello_gl: quit frame=N
 */
#include <GLES2/gl2.h>
#include <SDL2/SDL.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

static const char *vertex_src = "attribute vec2 pos;\n"
                                "attribute vec3 color;\n"
                                "uniform float angle;\n"
                                "varying vec3 v_color;\n"
                                "void main() {\n"
                                "    float c = cos(angle), s = sin(angle);\n"
                                "    gl_Position = vec4(c * pos.x - s * pos.y, s * pos.x + c * pos.y, 0.0, 1.0);\n"
                                "    v_color = color;\n"
                                "}\n";

static const char *fragment_src = "precision mediump float;\n"
                                  "varying vec3 v_color;\n"
                                  "void main() { gl_FragColor = vec4(v_color, 1.0); }\n";

static GLuint shader(GLenum kind, const char *src)
{
    GLuint s = glCreateShader(kind);
    glShaderSource(s, 1, &src, NULL);
    glCompileShader(s);
    GLint ok = 0;
    glGetShaderiv(s, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char why[512] = "";
        glGetShaderInfoLog(s, sizeof why, NULL, why);
        printf("hello_gl: shader: %s\n", why);
    }
    return s;
}

int main(int argc, char **argv)
{
    int uncapped = 0;
    for (int i = 1; i < argc; i++)
        if (!strcmp(argv[i], "--uncapped"))
            uncapped = 1;
    setvbuf(stdout, NULL, _IOLBF, 0);
    printf("hello_gl: init\n");
    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        printf("hello_gl: no video: %s\n", SDL_GetError());
        return 3;
    }
    SDL_GL_SetAttribute(SDL_GL_CONTEXT_PROFILE_MASK, SDL_GL_CONTEXT_PROFILE_ES);
    SDL_GL_SetAttribute(SDL_GL_CONTEXT_MAJOR_VERSION, 2);
    SDL_GL_SetAttribute(SDL_GL_CONTEXT_MINOR_VERSION, 0);
    SDL_Window *win = SDL_CreateWindow("hello_gl", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED, 1280, 720,
                                       SDL_WINDOW_OPENGL | SDL_WINDOW_RESIZABLE);
    SDL_GLContext gl = win ? SDL_GL_CreateContext(win) : NULL;
    if (!gl) {
        printf("hello_gl: no GL: %s\n", SDL_GetError());
        return 3;
    }
    SDL_GL_SetSwapInterval(uncapped ? 0 : 1);
    printf("hello_gl: GL %s on %s\n", (const char *)glGetString(GL_VERSION),
           (const char *)glGetString(GL_RENDERER));

    GLuint prog = glCreateProgram();
    glAttachShader(prog, shader(GL_VERTEX_SHADER, vertex_src));
    glAttachShader(prog, shader(GL_FRAGMENT_SHADER, fragment_src));
    glBindAttribLocation(prog, 0, "pos");
    glBindAttribLocation(prog, 1, "color");
    glLinkProgram(prog);
    glUseProgram(prog);
    GLint angle = glGetUniformLocation(prog, "angle");

    static const GLfloat verts[] = {
        /* x, y, r, g, b */
        0.0f, 0.6f, 1.0f, 0.3f, 0.2f, -0.55f, -0.4f, 0.2f, 0.9f, 0.3f, 0.55f, -0.4f, 0.2f, 0.4f, 1.0f,
    };
    GLuint vbo;
    glGenBuffers(1, &vbo);
    glBindBuffer(GL_ARRAY_BUFFER, vbo);
    glBufferData(GL_ARRAY_BUFFER, sizeof verts, verts, GL_STATIC_DRAW);
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 5 * sizeof(GLfloat), (void *)0);
    glVertexAttribPointer(1, 3, GL_FLOAT, GL_FALSE, 5 * sizeof(GLfloat), (void *)(2 * sizeof(GLfloat)));
    glEnableVertexAttribArray(0);
    glEnableVertexAttribArray(1);

    for (long frame = 1;; frame++) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev))
            if (ev.type == SDL_QUIT) {
                printf("hello_gl: quit frame=%ld\n", frame);
                SDL_GL_DeleteContext(gl);
                SDL_Quit();
                return 0;
            }
        int w, h;
        SDL_GL_GetDrawableSize(win, &w, &h);
        /* 16:9 in the middle of whatever the window is. */
        int vw = w, vh = w * 9 / 16;
        if (vh > h)
            vh = h, vw = h * 16 / 9;
        glViewport(0, 0, w, h);
        glClearColor(0.05f, 0.05f, 0.08f, 1.0f);
        glClear(GL_COLOR_BUFFER_BIT);
        glViewport((w - vw) / 2, (h - vh) / 2, vw, vh);
        glUniform1f(angle, (float)fmod(frame * 0.02, 2.0 * M_PI));
        glDrawArrays(GL_TRIANGLES, 0, 3);
        SDL_GL_SwapWindow(win);
        if (frame % 60 == 0)
            printf("hello_gl: alive frame=%ld\n", frame);
    }
}
