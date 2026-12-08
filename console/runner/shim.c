/* Optional development crash traces for dynamically linked games. */
#define _GNU_SOURCE
#include <fcntl.h>
#include <link.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <ucontext.h>
#include <unistd.h>

#if defined(__aarch64__) || defined(__x86_64__)
static struct { uintptr_t begin, end; } game_text[16];
static int game_text_count;
static uintptr_t game_load_bias;

static int executable_text(struct dl_phdr_info *info, size_t size, void *data)
{
    (void)size;
    (void)data;
    if (info->dlpi_name && *info->dlpi_name)
        return 0;
    game_load_bias = info->dlpi_addr;
    for (int i = 0; i < info->dlpi_phnum && game_text_count < 16; i++) {
        const ElfW(Phdr) *p = &info->dlpi_phdr[i];
        if (p->p_type != PT_LOAD || !(p->p_flags & PF_X))
            continue;
        game_text[game_text_count].begin = info->dlpi_addr + p->p_vaddr;
        game_text[game_text_count++].end = info->dlpi_addr + p->p_vaddr + p->p_memsz;
    }
    return 1;
}

static int crash_log_fd = -1;
static char crash_prefix[2200];
static size_t crash_prefix_len;

static char *append_game_pc(char *out, uintptr_t pc)
{
    for (int i = 0; i < game_text_count; ++i) {
        if (pc < game_text[i].begin || pc >= game_text[i].end)
            continue;
        uintptr_t offset = pc - game_load_bias;
        *out++ = ' ';
        for (int shift = (int)sizeof(offset) * 8 - 4; shift >= 0; shift -= 4)
            *out++ = "0123456789abcdef"[(offset >> shift) & 15];
        break;
    }
    return out;
}

static void crash_trace(int signum, siginfo_t *info, void *context)
{
    (void)info;
    ucontext_t *ctx = context;
#if defined(__aarch64__)
    uintptr_t pc = ctx->uc_mcontext.pc, fp = ctx->uc_mcontext.regs[29], sp = ctx->uc_mcontext.sp;
    uintptr_t lr = ctx->uc_mcontext.regs[30];
#else
    uintptr_t pc = ctx->uc_mcontext.gregs[REG_RIP], fp = ctx->uc_mcontext.gregs[REG_RBP];
    uintptr_t sp = ctx->uc_mcontext.gregs[REG_RSP];
#endif
    char line[sizeof crash_prefix + 512];
    memcpy(line, crash_prefix, crash_prefix_len);
    char *start = line + crash_prefix_len;
    char *end = append_game_pc(start, pc);
    uintptr_t recorded_lr = 0;
#if defined(__aarch64__)
    if (end == start && lr) {
        end = append_game_pc(end, lr - 1);
        if (end > start)
            recorded_lr = lr;
    }
#endif
    /* The kernel validates the source address on write. A corrupt frame or
     * a module without frame pointers ends the walk without another fault. */
    int fds[2];
    if (pipe(fds) == 0) {
        for (int i = 0; i < 24 && fp && fp >= sp && fp - sp < (32u << 20) &&
                                fp % sizeof(uintptr_t) == 0; ++i) {
            uintptr_t frame[2];
            if (write(fds[1], (const void *)fp, sizeof frame) != sizeof frame ||
                read(fds[0], frame, sizeof frame) != sizeof frame)
                break;
            if (frame[1] && !(i == 0 && frame[1] == recorded_lr))
                end = append_game_pc(end, frame[1] - 1);  /* the calling instruction */
            if (frame[0] <= fp)
                break;
            fp = frame[0];
        }
        close(fds[0]);
        close(fds[1]);
    }
    if (end > start) {
        *end++ = '\n';
        (void)!write(crash_log_fd, line, (size_t)(end - line));
    }
    /* SA_RESETHAND restored the default disposition before this redelivery. */
    raise(signum);
}

static void install_crash_trace(void)
{
    /* The supervisor appends to a regular run log. Keep that descriptor if
     * the game closes stderr or redirects it into a pipe with no reader. */
    struct stat status;
    if (fstat(STDERR_FILENO, &status) < 0 || !S_ISREG(status.st_mode))
        return;
    crash_log_fd = fcntl(STDERR_FILENO, F_DUPFD_CLOEXEC, 3);
    if (crash_log_fd < 0)
        return;
    char executable[1024];
    ssize_t length = readlink("/proc/self/exe", executable, sizeof executable);
    int binary_fd = open("/proc/self/exe", O_RDONLY | O_CLOEXEC);
    if (binary_fd >= 0 && fstat(binary_fd, &status) == 0) {
        crash_prefix_len = snprintf(crash_prefix, sizeof crash_prefix,
                                    "\ncouchmix-executable: %llx %llx ",
                                    (unsigned long long)status.st_dev,
                                    (unsigned long long)status.st_ino);
        if (length > 5 && length < (ssize_t)sizeof executable && !memcmp(executable, "/app/", 5)) {
            for (ssize_t i = 5; i < length; ++i) {
                unsigned char byte = (unsigned char)executable[i];
                crash_prefix[crash_prefix_len++] = "0123456789abcdef"[byte >> 4];
                crash_prefix[crash_prefix_len++] = "0123456789abcdef"[byte & 15];
            }
        }
    }
    if (binary_fd >= 0)
        close(binary_fd);
    static const char marker[] = "\ncouchmix-backtrace:";
    memcpy(crash_prefix + crash_prefix_len, marker, sizeof marker - 1);
    crash_prefix_len += sizeof marker - 1;
    static char emergency_stack[64 * 1024];
    stack_t previous, emergency = {.ss_sp = emergency_stack, .ss_size = sizeof emergency_stack};
    if (sigaltstack(NULL, &previous) == 0 && (previous.ss_flags & SS_DISABLE))
        sigaltstack(&emergency, NULL);
    int fatal[] = {SIGSEGV, SIGBUS, SIGILL, SIGFPE, SIGABRT};
    struct sigaction action = {.sa_sigaction = crash_trace, .sa_flags = SA_SIGINFO | SA_RESETHAND | SA_ONSTACK};
    sigemptyset(&action.sa_mask);
    for (size_t i = 0; i < sizeof fatal / sizeof fatal[0]; ++i) {
        struct sigaction existing;
        if (sigaction(fatal[i], NULL, &existing) == 0 && existing.sa_handler == SIG_DFL)
            sigaction(fatal[i], &action, NULL);
    }
}
#endif

__attribute__((constructor)) static void shim_init(void)
{
    const char *enabled = getenv("COUCHMIX_DEV_TRACE");
    if (!enabled || strcmp(enabled, "1") != 0)
        return;
    setvbuf(stdout, NULL, _IOLBF, 0);
#if defined(__aarch64__) || defined(__x86_64__)
    dl_iterate_phdr(executable_text, NULL);
    install_crash_trace();
#endif
}
