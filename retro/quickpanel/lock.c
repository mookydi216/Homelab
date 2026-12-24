/* The frame rate lock. Lower clocks cannot stop a light game from running at the full speed of the screen (77 pictures
 * a second on the R36H), so every new picture is held back here until its time has come.
 *
 * emulationstation.service loads this small library into every program the menu starts (see install.sh). It sits in
 * front of ioctl(), the call every game uses to put a picture on the screen, and reads the wanted rate from one small
 * file in memory that the panel writes. With no rate set it adds one comparison per call. */
#include "lock.h"
#include <dlfcn.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include <stdio.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

/* number of the call and size of its data, from drm.h; the same on 32 and 64 bit programs */
#define SHOWN(req) ((unsigned)(req) & 0xffff)
#define PAGE_FLIP 0x64b0
#define SET_PLANE 0x64b7
#define ATOMIC 0x64bc
#define ATOMIC_TEST_ONLY 0x0100

static int (*next_ioctl)(int, unsigned long, ...);
static const volatile qp_lock *wanted;
static int off, flips;
static uint32_t first_plane;
static int64_t due, looked;

static int64_t now_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000000000LL + t.tv_nsec;
}

/* the menu itself and the loading pictures keep their own speed */
__attribute__((constructor)) static void start(void) {
    static const char *const leave[] = {"emulationstatio", "ffplay", "mpv", "qp", "bash", "sh", "sudo", "nice"};
    char name[17] = "";
    next_ioctl = (int (*)(int, unsigned long, ...))dlsym(RTLD_NEXT, "ioctl");
    int f = open("/proc/self/comm", O_RDONLY | O_CLOEXEC);
    if (f >= 0) {
        if (read(f, name, 16) < 0)
            *name = 0;
        close(f);
    }
    name[strcspn(name, "\n")] = 0;
    for (unsigned i = 0; i < sizeof leave / sizeof *leave; i++)
        off |= !strcmp(name, leave[i]);
}

/* the panel may start after the game: look again once a second until its file is there */
static int panel_there(int64_t now) {
    if (!wanted && now - looked > 1000000000LL) {
        looked = now;
        int f = open(LOCK_FILE, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
        if (f >= 0) {
            char full[sizeof(qp_lock)];
            if (read(f, full, sizeof full) == sizeof full) {
                void *m = mmap(0, sizeof(qp_lock), PROT_READ, MAP_SHARED, f, 0);
                if (m != MAP_FAILED)
                    wanted = m;
            }
            close(f);
        }
    }
    return wanted && wanted->magic == LOCK_MAGIC;
}

static int rate(int64_t now) {
    if (!panel_there(now))
        return 0;
    int fps = wanted->fps;
    return fps >= 10 && fps <= 240 ? fps : 0;
}

static void hold(void) {
    int64_t now = now_ns();
    int fps = rate(now);
    if (!fps) {
        due = 0;
        return;
    }
    int64_t each = 1000000000LL / fps;
    if (!due || now - due > each) { /* the first picture, or the game is slower than the lock: nothing to make up for */
        due = now + each;
        return;
    }
    if (now < due) {
        struct timespec t = {due / 1000000000LL, due % 1000000000LL};
        while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &t, 0) == 4 /* EINTR */)
            ;
    }
    due += each;
}

/* is this call the one that shows a new picture? Some programs put several layers up for each picture: only the first
 * of them counts, and none at all in a program that flips pages. */
static int shows(unsigned long req, const void *arg) {
    switch (SHOWN(req)) {
    case PAGE_FLIP:
        flips = 1;
        return 1;
    case ATOMIC: /* struct drm_mode_atomic starts with its flags */
        if (*(const uint32_t *)arg & ATOMIC_TEST_ONLY)
            return 0;
        flips = 1;
        return 1;
    case SET_PLANE: { /* struct drm_mode_set_plane: plane, crtc, picture */
        const uint32_t *p = arg;
        if (flips || !p[2])
            return 0;
        if (!first_plane)
            first_plane = p[0];
        return p[0] == first_plane;
    }
    }
    return 0;
}

int ioctl(int fd, unsigned long req, ...) {
    va_list v;
    va_start(v, req);
    void *arg = va_arg(v, void *);
    va_end(v);
    if (!off && (req >> 8 & 0xff) == 0x64 && arg && shows(req, arg))
        hold();
    return next_ioctl ? next_ioctl(fd, req, arg) : (int)syscall(SYS_ioctl, fd, req, arg);
}

/* V-sync off: SDL is told not to wait for the screen. Games that bring their own SDL inside the program are not
 * reached. */
static int (*next_interval)(int);
static int asked = 1, waits = -1;

static int interval(void) {
    if (!next_interval)
        next_interval = (int (*)(int))dlsym(RTLD_NEXT, "SDL_GL_SetSwapInterval");
    int want = !off && panel_there(now_ns()) && wanted->tear ? 0 : asked;
    if (!next_interval || want == waits)
        return 0;
    waits = want;
    return next_interval(want);
}

int SDL_GL_SetSwapInterval(int n) {
    asked = n;
    waits = -1;
    return interval();
}

void SDL_GL_SwapWindow(void *window) {
    static void (*next)(void *);
    if (!next)
        next = (void (*)(void *))dlsym(RTLD_NEXT, "SDL_GL_SwapWindow");
    if (waits >= 0) /* only once the game has said what it wants */
        interval();
    if (next)
        next(window);
}

/* The panel's "Save states" page: RetroArch loads or saves the slot it is at, and that one file name is exchanged here for
 * the slot that was picked. Only while SLOT_FILE is there and a few seconds old, and only for the same game. */
static const char *other_slot(const char *path, char *o, size_t n) {
    const char *mark = 0;
    if (off || !path)
        return path;
    for (const char *q = path; (q = strstr(q, ".state")); q++)
        mark = q;
    if (!mark)
        return path;
    size_t base = mark - path + 6, k = base;
    while (path[k] >= '0' && path[k] <= '9')
        k++;
    if (path[k] && strcmp(path + k, ".png")) /* ".auto", ".undo" and the like stay */
        return path;
    int f = syscall(SYS_openat, AT_FDCWD, SLOT_FILE, O_RDONLY | O_CLOEXEC | O_NOFOLLOW, 0);
    if (f < 0)
        return path;
    struct stat s;
    char to[800];
    ssize_t r = fstat(f, &s) || s.st_uid || time(0) - s.st_mtime > 8 ? -1 : read(f, to, sizeof to - 1);
    close(f);
    if (r <= (ssize_t)base)
        r = r == (ssize_t)base ? r : -1;
    if (r < 0)
        return path;
    to[r] = 0;
    if (strncmp(to, path, base) || (size_t)snprintf(o, n, "%s%s", to, path + k) >= n)
        return path;
    return o;
}

#define NEXT(name)                                                                                                     \
    static __typeof__(name) *next;                                                                                     \
    if (!next)                                                                                                         \
        next = (__typeof__(name) *)dlsym(RTLD_NEXT, #name);                                                            \
    char other[840];                                                                                                   \
    path = other_slot(path, other, sizeof other)

#define OPEN(name)                                                                                                     \
    int name(const char *path, int how, ...) {                                                                         \
        va_list v;                                                                                                     \
        va_start(v, how);                                                                                              \
        int mode = (how & O_CREAT) || (how & O_TMPFILE) == O_TMPFILE ? va_arg(v, int) : 0;                             \
        va_end(v);                                                                                                     \
        NEXT(name);                                                                                                    \
        return next ? next(path, how, mode) : (int)syscall(SYS_openat, AT_FDCWD, path, how, mode);                     \
    }
#define FOPEN(name)                                                                                                    \
    FILE *name(const char *path, const char *how) {                                                                    \
        NEXT(name);                                                                                                    \
        return next ? next(path, how) : 0;                                                                             \
    }
OPEN(open)
OPEN(open64)
FOPEN(fopen)
FOPEN(fopen64)
