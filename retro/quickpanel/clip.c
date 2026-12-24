/* Keeps the last half minute of a game in memory and writes it to a file when asked:  qp clipd NAME   (the panel starts
 * it with a game when "Keep the last 30 seconds" is on, and ends it with the game). It reads the picture the screen is
 * showing, fifteen times a second and small, so the game itself has nothing to do with it. No sound. */
#include "conf.h"
#include "clip.h"
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <drm_fourcc.h>
#include <xf86drm.h>
#include <xf86drmMode.h>
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-function"
#define STB_IMAGE_WRITE_IMPLEMENTATION
#define STB_IMAGE_WRITE_STATIC
#define STBI_WRITE_NO_STDIO
#include "stb_image_write.h"
#pragma GCC diagnostic pop

#define RATE 15
#define FRAMES (CLIP_SECONDS * RATE)
#define CAT(o, ...) snprintf(o, sizeof o, __VA_ARGS__)

typedef struct {
    uint8_t *d;
    int n, room;
    int64_t t;
} pic;

static pic ring[FRAMES];
static int at, have, W, H;
static volatile sig_atomic_t save_it, over;

static void on_signal(int s) {
    if (s == SIGUSR2)
        save_it = 1;
    else
        over = 1;
}

static void put(void *x, void *data, int n) {
    pic *p = x;
    if (p->n + n > p->room) {
        int room = (p->n + n) * 5 / 4 + 4096;
        uint8_t *d = realloc(p->d, room);
        if (!d)
            return;
        p->d = d;
        p->room = room;
    }
    memcpy(p->d + p->n, data, n);
    p->n += n;
}

/* The layer the game draws on: the largest one with a picture that is not the panel's own. */
static uint32_t game_picture(qp_screen *s) {
    uint32_t best = 0;
    int64_t size = 0;
    drmModePlaneRes *r = drmModeGetPlaneResources(s->fd);
    for (unsigned i = 0; r && i < r->count_planes; i++) {
        drmModePlane *p = drmModeGetPlane(s->fd, r->planes[i]);
        if (p && p->fb_id && p->crtc_id == s->crtc && p->plane_id != s->plane) {
            drmModeFB2 *f = drmModeGetFB2(s->fd, p->fb_id);
            if (f && (int64_t)f->width * f->height > size) {
                size = (int64_t)f->width * f->height;
                best = p->fb_id;
            }
            if (f) {
                for (int k = 0; k < 4; k++)
                    if (f->handles[k] && (!k || f->handles[k] != f->handles[k - 1]))
                        drmCloseBufferHandle(s->fd, f->handles[k]);
                drmModeFreeFB2(f);
            }
        }
        drmModeFreePlane(p);
    }
    drmModeFreePlaneResources(r);
    return best;
}

/* one small RGB picture, turned the way the player sees it; 0 = done */
static int look(qp_screen *s, int turn, uint8_t **rgb) {
    uint32_t id = game_picture(s);
    drmModeFB2 *f = id ? drmModeGetFB2(s->fd, id) : 0;
    if (!f)
        return -ENOENT;
    int bytes = f->pixel_format == DRM_FORMAT_RGB565 ? 2 : 4, swap = 0, r = 0, dma = -1;
    if (f->pixel_format == DRM_FORMAT_XBGR8888 || f->pixel_format == DRM_FORMAT_ABGR8888)
        swap = 1;
    else if (f->pixel_format != DRM_FORMAT_XRGB8888 && f->pixel_format != DRM_FORMAT_ARGB8888 && bytes != 2)
        r = -ENOTSUP;
    if (f->flags & DRM_MODE_FB_MODIFIERS && f->modifier != DRM_FORMAT_MOD_LINEAR && f->modifier != DRM_FORMAT_MOD_INVALID)
        r = -ENOTSUP; /* packed by the graphics chip */
    int w = f->width, h = f->height, pitch = f->pitches[0];
    size_t len = f->offsets[0] + (size_t)pitch * h;
    uint8_t *m = MAP_FAILED;
    if (!r && drmPrimeHandleToFD(s->fd, f->handles[0], DRM_CLOEXEC, &dma))
        r = -errno;
    if (!r) {
        m = mmap(0, len, PROT_READ, MAP_SHARED, dma, 0);
        if (m == MAP_FAILED)
            r = -errno;
    }
    if (!r) {
        struct {
            uint64_t flags;
        } sync = {1 /* read, start */};
        if (ioctl(dma, _IOW('b', 0, uint64_t), &sync)) {
        }
        int sw = turn & 1 ? h : w, sh = turn & 1 ? w : h; /* as the player sees it */
        int oh = sh < 240 ? sh & ~7 : 240, ow = (sw * oh / sh + 4) & ~7;
        if (ow > 432)
            ow = 432;
        if (ow != W || oh != H || !*rgb) {
            W = ow;
            H = oh;
            have = at = 0;
            *rgb = realloc(*rgb, W * H * 3);
        }
        /* whole lines are copied first: reading that memory dot by dot is slow */
        static uint8_t *line;
        static int line_n, line_y;
        if (line_n < pitch) {
            line = realloc(line, pitch);
            line_n = pitch;
        }
        line_y = -1;
        int lines = turn & 1 ? W : H, dots = turn & 1 ? H : W;
        for (int j = 0; j < lines && *rgb && line; j++) {
            int y = (2 * j + 1) * h / (2 * lines);
            if (y != line_y)
                memcpy(line, m + f->offsets[0] + (size_t)y * pitch, pitch);
            line_y = y;
            for (int i = 0; i < dots; i++) {
                int x = (2 * i + 1) * w / (2 * dots), x2 = x + (x + 1 < w), R, G, B;
                if (bytes == 2) {
                    uint16_t c = ((uint16_t *)line)[x];
                    R = (c >> 11) << 3;
                    G = (c >> 5 & 63) << 2;
                    B = (c & 31) << 3;
                } else {
                    uint32_t a = ((uint32_t *)line)[x], b = ((uint32_t *)line)[x2];
                    R = ((a >> 16 & 255) + (b >> 16 & 255)) / 2;
                    G = ((a >> 8 & 255) + (b >> 8 & 255)) / 2;
                    B = ((a & 255) + (b & 255)) / 2;
                }
                int X = i, Y = j; /* the picture lies turned by "turn" quarters in the screen's memory */
                if (turn == 1)
                    X = j, Y = H - 1 - i;
                else if (turn == 2)
                    X = W - 1 - i, Y = H - 1 - j;
                else if (turn == 3)
                    X = W - 1 - j, Y = i;
                uint8_t *o = *rgb + (Y * W + X) * 3;
                o[0] = swap ? B : R;
                o[1] = G;
                o[2] = swap ? R : B;
            }
        }
        sync.flags = 1 | 4;
        if (ioctl(dma, _IOW('b', 0, uint64_t), &sync)) {
        }
        munmap(m, len);
    }
    if (dma >= 0)
        close(dma);
    for (int k = 0; k < 4; k++)
        if (f->handles[k] && (!k || f->handles[k] != f->handles[k - 1]))
            drmCloseBufferHandle(s->fd, f->handles[k]);
    drmModeFreeFB2(f);
    return r;
}

static void w4(FILE *f, uint32_t v) {
    fwrite(&v, 4, 1, f);
}

/* the simplest film file there is: an AVI made of the JPEG pictures as they are */
static int film(const char *file) {
    FILE *f = fopen(file, "wbe");
    if (!f)
        return -1;
    int first = (at - have + FRAMES) % FRAMES;
    int64_t len = ring[(at + FRAMES - 1) % FRAMES].t - ring[first].t;
    uint32_t us = have > 1 ? len / (have - 1) : 1000000 / RATE, body = 4, big_ = 0;
    for (int i = 0; i < have; i++) {
        uint32_t n = ring[(first + i) % FRAMES].n;
        body += 8 + ((n + 1) & ~1u);
        big_ = n > big_ ? n : big_;
    }
    uint32_t head = 4 + 8 + 56 + 12 + 8 + 56 + 8 + 40;
#define TAG(s) fwrite(s, 4, 1, f)
    TAG("RIFF"), w4(f, 4 + 8 + head + 8 + body + 8 + have * 16), TAG("AVI ");
    TAG("LIST"), w4(f, head), TAG("hdrl"), TAG("avih"), w4(f, 56);
    uint32_t a[14] = {us, 0, 0, 0x10, have, 0, 1, big_, W, H};
    fwrite(a, 56, 1, f);
    TAG("LIST"), w4(f, 4 + 8 + 56 + 8 + 40), TAG("strl"), TAG("strh"), w4(f, 56), TAG("vids"), TAG("MJPG");
    uint32_t b[12] = {0, 0, 0, us, 1000000, 0, have, big_, 10000, 0, 0, (uint32_t)W | (uint32_t)H << 16};
    fwrite(b, 48, 1, f);
    TAG("strf"), w4(f, 40), w4(f, 40), w4(f, W), w4(f, H), w4(f, 1 | 24 << 16), TAG("MJPG");
    uint32_t c[5] = {W * H * 3};
    fwrite(c, 20, 1, f);
    TAG("LIST"), w4(f, body), TAG("movi");
    for (int i = 0; i < have; i++) {
        pic *p = &ring[(first + i) % FRAMES];
        TAG("00dc"), w4(f, p->n), fwrite(p->d, p->n, 1, f);
        if (p->n & 1)
            fputc(0, f);
    }
    TAG("idx1"), w4(f, have * 16);
    for (uint32_t i = 0, o = 4; (int)i < have; i++) {
        uint32_t n = ring[(first + i) % FRAMES].n;
        TAG("00dc"), w4(f, 0x10), w4(f, o), w4(f, n);
        o += 8 + ((n + 1) & ~1u);
    }
    int bad = ferror(f);
    return fclose(f) || bad;
}

static void say(const char *t) {
    int f = open(BANNER, O_CREAT | O_TRUNC | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0644);
    if (f >= 0) {
        if (write(f, t, strlen(t)) < 0) {
        }
        close(f);
    }
}

/* a child does this, so the next half minute goes on being kept */
static void write_clip(const char *game) {
    char name[100], file[300], out[320], when[40];
    struct tm m;
    time_t now = time(0);
    localtime_r(&now, &m);
    strftime(when, sizeof when, "%Y-%m-%d %H.%M.%S", &m);
    CAT(name, "%s", game);
    for (char *q = name; *q; q++)
        if (strchr("/\\:*?\"<>|\n\t", *q) || (*q == '.' && q == name))
            *q = '_';
    if (mkdir(CLIPS, 0755)) {
    }
    CAT(file, CLIPS "/%s %s.avi", name, when);
    CAT(out, "%.*s.mp4", (int)strlen(file) - 4, file);
    if (film(file)) {
        unlink(file);
        say("The clip could not be written. Is the card full?");
        _exit(1);
    }
    say("Clip saved in the folder clips");
    note_add("Clip saved", game);
    /* phones like the other kind of file better, and it is much smaller */
    pid_t k = fork();
    if (!k) {
        int z = open("/dev/null", O_RDWR);
        dup2(z, 0), dup2(z, 1), dup2(z, 2);
        execlp("ffmpeg", "ffmpeg", "-y", "-v", "error", "-threads", "1", "-i", file, "-c:v", "libx264", "-preset",
               "veryfast", "-crf", "24", "-pix_fmt", "yuv420p", "-movflags", "+faststart", out, (char *)0);
        _exit(127);
    }
    int st = 1;
    struct stat a;
    waitpid(k, &st, 0);
    if (!st && !stat(out, &a) && a.st_size > 1000)
        unlink(file);
    else
        unlink(out);
    _exit(0);
}

int clip_main(qp_hw *h, const char *game) {
    qp_screen s;
    uint8_t *rgb = 0;
    memset(&s, 0, sizeof s);
    signal(SIGUSR2, on_signal);
    signal(SIGTERM, on_signal);
    signal(SIGCHLD, SIG_DFL);
    setpriority(PRIO_PROCESS, 0, 10);
    if (scr_open(&s, 0))
        return 1;
    int misses = 0;
    int64_t next = now_us();
    while (!over) {
        next += 1000000 / RATE;
        int64_t t = now_us();
        if (next > t)
            usleep(next - t);
        else
            next = t;
        while (waitpid(-1, 0, WNOHANG) > 0)
            ;
        if (save_it) {
            save_it = 0;
            if (have < RATE)
                say("Nothing to save yet");
            else {
                pid_t k = fork();
                if (!k)
                    write_clip(game);
            }
        }
        if (!access("/dev/shm/quickpanel.open", F_OK))
            continue; /* the panel is over the game */
        int r = look(&s, h->rotate & 3, &rgb);
        if (r == -ENOENT)
            continue;
        if (r) {
            if (++misses > 20) {
                fprintf(stderr, "clips: this screen cannot be read (%s)\n", strerror(-r));
                return 3;
            }
            continue;
        }
        misses = 0;
        pic *p = &ring[at];
        p->n = 0;
        p->t = now_us();
        if (!stbi_write_jpg_to_func(put, p, W, H, 3, rgb, 70) || p->n < 100)
            continue;
        at = (at + 1) % FRAMES;
        have += have < FRAMES;
    }
    return 0;
}
