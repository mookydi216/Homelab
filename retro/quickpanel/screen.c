#include "qp.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <glob.h>
#include <signal.h>
#include <time.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <xf86drm.h>
#include <xf86drmMode.h>
#include <drm_fourcc.h>

int64_t now_us(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000000LL + t.tv_nsec / 1000;
}

static int plane_type(int fd, uint32_t id) {
    int t = -1;
    drmModeObjectProperties *o = drmModeObjectGetProperties(fd, id, DRM_MODE_OBJECT_PLANE);
    for (unsigned i = 0; o && i < o->count_props; i++) {
        drmModePropertyRes *p = drmModeGetProperty(fd, o->props[i]);
        if (p && !strcmp(p->name, "type"))
            t = o->prop_values[i];
        drmModeFreeProperty(p);
    }
    drmModeFreeObjectProperties(o);
    return t;
}

/* The screen in use: a TV before the built-in one, when both have a picture. Only what the kernel already knows is
 * read, nothing is probed. */
static int find(int fd, uint32_t *crtc, int *ci, int *outside, drmModeModeInfo *mode) {
    drmModeRes *r = drmModeGetResources(fd);
    int best = 0;
    for (int i = 0; r && i < r->count_connectors; i++) {
        drmModeConnector *c = drmModeGetConnectorCurrent(fd, r->connectors[i]);
        if (!c)
            continue;
        uint32_t want = 0;
        if (c->encoder_id) {
            drmModeEncoder *e = drmModeGetEncoder(fd, c->encoder_id);
            if (e) {
                want = e->crtc_id;
                drmModeFreeEncoder(e);
            }
        }
        int in = c->connector_type == DRM_MODE_CONNECTOR_DSI || c->connector_type == DRM_MODE_CONNECTOR_LVDS ||
                 c->connector_type == DRM_MODE_CONNECTOR_eDP || c->connector_type == DRM_MODE_CONNECTOR_DPI ||
                 c->connector_type == DRM_MODE_CONNECTOR_Unknown;
        int score = c->connection == DRM_MODE_DISCONNECTED ? 0 : in ? 1 : 2;
        drmModeFreeConnector(c);
        if (!want || score <= best)
            continue;
        drmModeCrtc *k = drmModeGetCrtc(fd, want);
        if (k && k->mode_valid && k->mode.hdisplay)
            for (int q = 0; q < r->count_crtcs; q++)
                if (r->crtcs[q] == want) {
                    *crtc = want;
                    *ci = q;
                    *mode = k->mode;
                    *outside = !in;
                    best = score;
                }
        drmModeFreeCrtc(k);
    }
    for (int i = 0; r && i < r->count_crtcs && !best; i++) {
        drmModeCrtc *k = drmModeGetCrtc(fd, r->crtcs[i]);
        if (k && k->mode_valid && k->mode.hdisplay) {
            *crtc = k->crtc_id;
            *ci = i;
            *mode = k->mode;
            *outside = 0;
            best = 1;
        }
        drmModeFreeCrtc(k);
    }
    drmModeFreeResources(r);
    return best;
}

int scr_moved(qp_screen *s) {
    uint32_t c = 0;
    int ci, o;
    drmModeModeInfo m;
    if (!find(s->fd, &c, &ci, &o, &m))
        return 0;
    return c != s->crtc || m.hdisplay != s->w || m.vdisplay != s->h;
}

/* only ever cardN: opening controlDN upset the R36H's kernel */
int scr_open(qp_screen *s, const char *force) {
    memset(s, 0, sizeof *s);
    s->fd = -1;
    for (int c = 0; c < 4; c++) {
        char n[32];
        snprintf(n, sizeof n, "/dev/dri/card%d", c);
        int fd = open(n, O_RDWR | O_CLOEXEC);
        if (fd < 0)
            continue;
        drmModeModeInfo m;
        if (!find(fd, &s->crtc, &s->ci, &s->outside, &m)) {
            close(fd);
            continue;
        }
        s->w = m.hdisplay;
        s->h = m.vdisplay;
        s->hz = m.vrefresh             ? (int)m.vrefresh
                : m.htotal && m.vtotal ? (int)(m.clock * 1000 / (m.htotal * m.vtotal))
                                       : 60;
        s->fd = fd;
        drmSetClientCap(fd, DRM_CLIENT_CAP_UNIVERSAL_PLANES, 1);
        if (drmIsMaster(fd))
            drmDropMaster(fd); /* never keep a game from taking the screen */
        drmModePlaneRes *pr = drmModeGetPlaneResources(fd);
        uint32_t spare[12];
        int ns = 0;
        for (int pass = 0; pass < 2; pass++)
            for (unsigned i = 0; pr && i < pr->count_planes; i++) {
                drmModePlane *p = drmModeGetPlane(fd, pr->planes[i]);
                if (!p)
                    continue;
                int argb = 0;
                for (unsigned f = 0; f < p->count_formats; f++)
                    argb |= p->formats[f] == DRM_FORMAT_ARGB8888;
                if (p->possible_crtcs >> s->ci & 1) {
                    int t = plane_type(fd, p->plane_id);
                    if (!pass && t == DRM_PLANE_TYPE_PRIMARY && (!s->primary || p->crtc_id == s->crtc))
                        s->primary = p->plane_id;
                    if (pass && argb && p->plane_id != s->primary && t == DRM_PLANE_TYPE_OVERLAY && s->n_cand < 12)
                        s->cand[s->n_cand++] = p->plane_id;
                    if (pass && argb && p->plane_id != s->primary && t == DRM_PLANE_TYPE_PRIMARY && ns < 12)
                        spare[ns++] = p->plane_id;
                }
                drmModeFreePlane(p);
            }
        drmModeFreePlaneResources(pr);
        /* tried from the last to the first: true overlays first (last one = highest), then "main" layers nobody uses
         * (RK3566 has three) */
        if (ns) {
            int k = ns;
            if (k + s->n_cand > 12)
                k = 12 - s->n_cand;
            memmove(s->cand + k, s->cand, s->n_cand * sizeof *s->cand);
            memcpy(s->cand, spare, k * sizeof *spare);
            s->n_cand += k;
        }
        if (force && !strcmp(force, "frozen"))
            s->n_cand = 0;
        for (int i = s->n_cand; i-- && !s->plane;) {
            drmModePlane *p = drmModeGetPlane(fd, s->cand[i]);
            if (p && !p->fb_id)
                s->plane = s->cand[i];
            drmModeFreePlane(p);
        }
        snprintf(s->why, sizeof s->why,
                 s->plane ? "spare layer %u over the picture" : "no spare layer, frozen full screen", s->plane);
        return 0;
    }
    snprintf(s->why, sizeof s->why, "no display card");
    return -1;
}

static int zpos(qp_screen *s, uint32_t plane, uint32_t *prop, uint64_t *max) {
    int v = -1;
    drmModeObjectProperties *o = drmModeObjectGetProperties(s->fd, plane, DRM_MODE_OBJECT_PLANE);
    for (unsigned i = 0; o && i < o->count_props; i++) {
        drmModePropertyRes *p = drmModeGetProperty(s->fd, o->props[i]);
        if (p && !strcasecmp(p->name, "zpos")) {
            v = o->prop_values[i];
            if (prop) {
                *prop = p->flags & DRM_MODE_PROP_IMMUTABLE ? 0 : p->prop_id;
                *max = p->count_values > 1 ? p->values[1] : 0;
            }
        }
        drmModeFreeProperty(p);
    }
    drmModeFreeObjectProperties(o);
    return v;
}

/* our layer has to lie above every layer that shows something */
static void on_top(qp_screen *s) {
    uint32_t prop = 0;
    uint64_t max = 0;
    int mine = zpos(s, s->plane, &prop, &max), top = -1;
    if (mine < 0 || !prop)
        return;
    drmModePlaneRes *pr = drmModeGetPlaneResources(s->fd);
    for (unsigned i = 0; pr && i < pr->count_planes; i++) {
        drmModePlane *p = drmModeGetPlane(s->fd, pr->planes[i]);
        if (p && p->fb_id && p->crtc_id == s->crtc && p->plane_id != s->plane) {
            int z = zpos(s, p->plane_id, 0, 0);
            if (z > top)
                top = z;
        }
        drmModeFreePlane(p);
    }
    drmModeFreePlaneResources(pr);
    if (mine <= top && (int)max > mine)
        drmModeObjectSetProperty(s->fd, s->plane, DRM_MODE_OBJECT_PLANE, prop, max);
}

/* On RK3566 the highest layers only take packed pictures, and nothing says so beforehand. So each is tried with a
 * see-through picture. */
int scr_probe(qp_screen *s) {
    qp_surf b;
    uint32_t was = s->plane;
    s->plane = 1;
    int e = surf_make(s, &b, 64, 64);
    s->plane = 0;
    if (!e)
        for (int i = s->n_cand; i-- && !s->plane;) {
            drmModePlane *p = drmModeGetPlane(s->fd, s->cand[i]);
            int free_ = p && (!p->fb_id || (s->shown && s->cand[i] == was));
            drmModeFreePlane(p);
            if (!free_)
                continue;
            if (!drmModeSetPlane(s->fd, s->cand[i], s->crtc, b.fb, 0, 0, 0, 64, 64, 0, 0, 64 << 16, 64 << 16)) {
                drmModeSetPlane(s->fd, s->cand[i], s->crtc, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0);
                s->plane = s->cand[i];
            }
        }
    surf_free(s, &b);
    if (s->plane)
        on_top(s);
    snprintf(s->why, sizeof s->why, s->plane ? "spare layer %u over the picture" : "no spare layer, frozen full screen",
             s->plane);
    return s->plane != 0;
}

int scr_busy(qp_screen *s) {
    if (!s->plane || s->shown)
        return 0;
    drmModePlane *p = drmModeGetPlane(s->fd, s->plane);
    int b = p && p->fb_id;
    drmModeFreePlane(p);
    return b;
}

int scr_buffer(qp_screen *s, int w, int h) {
    struct drm_mode_create_dumb c = {.width = w, .height = h, .bpp = 32};
    if (drmIoctl(s->fd, DRM_IOCTL_MODE_CREATE_DUMB, &c))
        return -errno;
    s->handle = c.handle;
    s->pitch = c.pitch;
    s->size = c.size;
    s->pw = w;
    s->ph = h;
    uint32_t a[4] = {c.handle}, p[4] = {c.pitch}, o[4] = {0};
    if (drmModeAddFB2(s->fd, w, h, s->plane ? DRM_FORMAT_ARGB8888 : DRM_FORMAT_XRGB8888, a, p, o, &s->fb, 0))
        return -errno;
    struct drm_mode_map_dumb m = {.handle = c.handle};
    if (drmIoctl(s->fd, DRM_IOCTL_MODE_MAP_DUMB, &m))
        return -errno;
    s->px = mmap(0, c.size, PROT_READ | PROT_WRITE, MAP_SHARED, s->fd, m.offset);
    if (s->px == MAP_FAILED) {
        s->px = 0;
        return -errno;
    }
    return 0;
}

int scr_owned(int pid, int fd) {
    char n[64];
    struct stat st;
    snprintf(n, sizeof n, "/proc/%d/fd/%d", pid, fd);
    return !stat(n, &st) && S_ISCHR(st.st_mode) && major(st.st_rdev) == 226 && minor(st.st_rdev) < 64;
}

int scr_owner_at(int *fd) {
    glob_t g;
    int pid = 0;
    if (glob("/proc/[0-9]*/fd", 0, 0, &g))
        return 0; /* the program with a card open, but not us or our helpers */
    for (size_t i = 0; i < g.gl_pathc; i++) {
        int p = atoi(g.gl_pathv[i] + 6);
        if (p == getpid())
            continue;
        for (int f = 0; f < 40; f++)
            if (scr_owned(p, f)) {
                char n[64], c[20] = "";
                snprintf(n, sizeof n, "/proc/%d/comm", p);
                FILE *q = fopen(n, "re");
                if (q) {
                    if (!fgets(c, sizeof c, q))
                        *c = 0;
                    fclose(q);
                }
                if (strcmp(c, "qp\n")) {
                    pid = p;
                    if (fd)
                        *fd = f;
                }
                break;
            }
    }
    globfree(&g);
    return pid;
}

int scr_owner(void) {
    return scr_owner_at(0);
}

volatile int scr_halt;

int freeze(int pid) {
    return pid > 1 && !kill(pid, SIGSTOP) ? 0 : -1;
}

int thaw(int pid) {
    return pid > 1 && !kill(pid, SIGCONT) ? 0 : -1;
}

int scr_show(qp_screen *s, int x, int y) {
    if (!s->fb)
        return -EINVAL;
    if (!s->plane) {
        drmModePlane *p = drmModeGetPlane(s->fd, s->primary);
        if (!p)
            return -errno;
        s->old_fb = p->fb_id;
        drmModeFreePlane(p);
        s->frozen = scr_owner();
        if (!s->old_fb || freeze(s->frozen)) {
            s->frozen = 0;
            return -EPERM;
        }
        usleep(20000);
        x = y = 0;
    }
    if (drmModeSetPlane(s->fd, s->plane ? s->plane : s->primary, s->crtc, s->fb, 0, x, y, s->pw, s->ph, 0, 0,
                        s->pw << 16, s->ph << 16)) {
        int e = errno;
        if (s->frozen)
            thaw(s->frozen);
        s->frozen = 0;
        return -e;
    }
    s->shown = 1;
    return 0;
}

int scr_hide(qp_screen *s) {
    int r = 0;
    if (!s->shown)
        return 0;
    if (s->plane)
        r = drmModeSetPlane(s->fd, s->plane, s->crtc, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0);
    else
        r = drmModeSetPlane(s->fd, s->primary, s->crtc, s->old_fb, 0, 0, 0, s->w, s->h, 0, 0, s->w << 16, s->h << 16);
    if (s->frozen) {
        thaw(s->frozen);
        s->frozen = 0;
    }
    s->shown = 0;
    return r ? -errno : 0;
}

void scr_close(qp_screen *s) {
    scr_hide(s);
    if (s->px)
        munmap(s->px, s->size);
    if (s->fb)
        drmModeRmFB(s->fd, s->fb);
    if (s->handle) {
        struct drm_mode_destroy_dumb d = {.handle = s->handle};
        drmIoctl(s->fd, DRM_IOCTL_MODE_DESTROY_DUMB, &d);
    }
    if (s->fd >= 0)
        close(s->fd);
    s->fd = -1;
}

/* frames per second of the running game: once per screen refresh, has its picture buffer changed? */
int scr_fps(qp_screen *s, uint32_t plane, int ms, float *fps, float *worst) {
    uint32_t last = 0, id[8];
    int k = 0, n = -1;
    int64_t t0 = now_us(), lt = 0, first = 0;
    *worst = 0;
    if (plane)
        id[k++] = plane;
    else {
        drmModePlaneRes *pr = drmModeGetPlaneResources(s->fd);
        for (unsigned i = 0; pr && i < pr->count_planes && k < 8; i++) {
            drmModePlane *p = drmModeGetPlane(s->fd, pr->planes[i]);
            if (p && p->fb_id && p->crtc_id == s->crtc && p->plane_id != s->plane)
                id[k++] = p->plane_id;
            drmModeFreePlane(p);
        }
        drmModeFreePlaneResources(pr);
        if (!k)
            id[k++] = s->primary;
    } /* a game may draw on any layer, not only the main one */
    while (now_us() - t0 < ms * 1000LL) {
        if (scr_halt)
            return -1;
        drmVBlank v = {.request = {.type = DRM_VBLANK_RELATIVE | (s->ci == 1 ? DRM_VBLANK_SECONDARY
                                                                             : (s->ci << DRM_VBLANK_HIGH_CRTC_SHIFT) &
                                                                                   DRM_VBLANK_HIGH_CRTC_MASK),
                                   .sequence = 1}};
        if (drmWaitVBlank(s->fd, &v))
            return -errno;
        uint32_t f = 0;
        for (int i = 0; i < k; i++) {
            drmModePlane *p = drmModeGetPlane(s->fd, id[i]);
            if (!p)
                return -errno;
            f = f * 16777619u ^ p->fb_id;
            drmModeFreePlane(p);
        }
        if (f != last) {
            int64_t t = now_us();
            n++;
            if (!lt)
                first = t;
            else if ((t - lt) / 1000.f > *worst)
                *worst = (t - lt) / 1000.f;
            lt = t;
            last = f;
        }
    }
    *fps = n > 0 ? n * 1e6f / (lt - first) : 0;
    return 0;
}

/* the panel's own pictures: made once, kept, shown on the spare layer (or, frozen, in place of the game's picture) */
int surf_make(qp_screen *s, qp_surf *b, int w, int h) {
    memset(b, 0, sizeof *b);
    struct drm_mode_create_dumb c = {.width = w, .height = h, .bpp = 32};
    if (drmIoctl(s->fd, DRM_IOCTL_MODE_CREATE_DUMB, &c))
        return -errno;
    b->handle = c.handle;
    b->pitch = c.pitch;
    b->size = c.size;
    b->w = w;
    b->h = h;
    uint32_t a[4] = {c.handle}, p[4] = {c.pitch}, o[4] = {0};
    if (drmModeAddFB2(s->fd, w, h, s->plane ? DRM_FORMAT_ARGB8888 : DRM_FORMAT_XRGB8888, a, p, o, &b->fb, 0))
        return -errno;
    struct drm_mode_map_dumb m = {.handle = c.handle};
    if (drmIoctl(s->fd, DRM_IOCTL_MODE_MAP_DUMB, &m))
        return -errno;
    b->px = mmap(0, c.size, PROT_READ | PROT_WRITE, MAP_SHARED, s->fd, m.offset);
    if (b->px == MAP_FAILED) {
        b->px = 0;
        return -errno;
    }
    memset(b->px, 0, c.size);
    return 0;
}

void surf_free(qp_screen *s, qp_surf *b) {
    if (b->px)
        munmap(b->px, b->size);
    if (b->fb)
        drmModeRmFB(s->fd, b->fb);
    if (b->handle) {
        struct drm_mode_destroy_dumb d = {.handle = b->handle};
        drmIoctl(s->fd, DRM_IOCTL_MODE_DESTROY_DUMB, &d);
    }
    memset(b, 0, sizeof *b);
}

int surf_show(qp_screen *s, qp_surf *b, int x, int y) {
    if (!b->fb)
        return -EINVAL;
    if (!s->plane && !s->shown) {
        drmModePlane *p = drmModeGetPlane(s->fd, s->primary);
        if (!p)
            return -errno;
        s->old_fb = p->fb_id;
        drmModeFreePlane(p);
        s->frozen = scr_owner();
        if (!s->old_fb || freeze(s->frozen)) {
            s->frozen = 0;
            return -EPERM;
        }
        usleep(20000);
    }
    if (drmModeSetPlane(s->fd, s->plane ? s->plane : s->primary, s->crtc, b->fb, 0, x, y, b->w, b->h, 0, 0, b->w << 16,
                        b->h << 16)) {
        int e = errno;
        if (s->frozen && !s->shown) {
            thaw(s->frozen);
            s->frozen = 0;
        }
        return -e;
    }
    s->shown = 1;
    return 0;
}

int scr_vsync(qp_screen *s) {
    drmVBlank v = {.request = {.type = DRM_VBLANK_RELATIVE |
                                       (s->ci == 1 ? DRM_VBLANK_SECONDARY
                                                   : (s->ci << DRM_VBLANK_HIGH_CRTC_SHIFT) & DRM_VBLANK_HIGH_CRTC_MASK),
                               .sequence = 1}};
    return drmWaitVBlank(s->fd, &v) ? -errno : 0;
}

/* night mode: less blue and a little less green through the screen's colour table, 0 = normal, 100 = strongest */
int scr_night(qp_screen *s, int strength) {
    drmModeCrtc *c = drmModeGetCrtc(s->fd, s->crtc);
    int n = c ? c->gamma_size : 0, e = -1;
    drmModeFreeCrtc(c);
    if (n < 2 || n > 1024)
        return -1;
    uint16_t r[1024], g[1024], b[1024];
    for (int i = 0; i < n; i++) {
        int v = 65535L * i / (n - 1);
        r[i] = v;
        g[i] = v - (long)v * strength * 28 / 10000;
        b[i] = v - (long)v * strength * 62 / 10000;
    }
    e = drmModeCrtcSetGamma(s->fd, s->crtc, n, r, g, b);
    return e ? -1 : 0;
}

/* the screen chip's own picture settings, 0..100 with 50 = normal; v <0 = only read. Returns -1 when it has none by
 * that name */
int scr_colour(qp_screen *s, const char *name, int v) {
    int out = -1;
    drmModeRes *r = drmModeGetResources(s->fd);
    for (int i = 0; r && i < r->count_connectors && out < 0; i++) {
        drmModeConnector *c = drmModeGetConnector(s->fd, r->connectors[i]);
        if (c && c->connection != DRM_MODE_DISCONNECTED)
            for (int k = 0; k < c->count_props && out < 0; k++) {
                drmModePropertyRes *p = drmModeGetProperty(s->fd, c->props[k]);
                if (p && !strcmp(p->name, name) && p->count_values == 2 && p->values[1] > p->values[0]) {
                    uint64_t lo = p->values[0], hi = p->values[1], now = c->prop_values[k];
                    if (v >= 0) {
                        now = lo + ((hi - lo) * v + 50) / 100;
                        if (drmModeConnectorSetProperty(s->fd, c->connector_id, p->prop_id, now))
                            now = c->prop_values[k];
                    }
                    out = ((now - lo) * 100 + (hi - lo) / 2) / (hi - lo);
                }
                drmModeFreeProperty(p);
            }
        drmModeFreeConnector(c);
    }
    drmModeFreeResources(r);
    return out;
}
