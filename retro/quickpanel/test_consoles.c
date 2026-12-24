/* PC test: every console dArkOS builds for, played by a pretend display chip and the real dArkOS files.
 * test_consoles DARKOS_FOLDER OUT_FOLDER    checks buttons, layer choice, turning, a TV, a game that takes the layer,
 * no layer at all */
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <unistd.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <linux/input.h>
#include <xf86drm.h>
#include <xf86drmMode.h>
static int fake_open(const char *p, int fl, ...);
#include "hw.c"
#undef CAT
#define open fake_open
#include "screen.c"
#undef open
#define main qp_main
#include "main.c"
#undef main

/* --- the pretend chip --- */
typedef struct {
    uint32_t id, crtcs;
    int type, packed, z, fixed;
    uint32_t fb, crtc;
    int x, y, w, h;
} pl;

static pl L[12];
static int nl, SW, SH, TV, refuse;

static struct {
    uint32_t off, w, h, pitch;
} B[64];

static int nb = 1;
static uint32_t used;
static int mem = -1;

static int fake_open(const char *p, int fl, ...) {
    (void)fl;
    if (strncmp(p, "/dev/dri/card", 13)) {
        errno = ENOENT;
        return -1;
    }
    if (p[13] != '0')
        return -1;
    if (mem < 0) {
        mem = memfd_create("chip", 0);
        if (ftruncate(mem, 400 << 20))
            return -1;
    }
    return dup(mem);
}

#define NEW(T) ((T *)calloc(1, sizeof(T)))

drmModeResPtr drmModeGetResources(int f) {
    (void)f;
    drmModeRes *r = NEW(drmModeRes);
    static uint32_t c[2] = {50, 60}, k[2] = {70, 80};
    r->count_crtcs = 2;
    r->crtcs = c;
    r->count_connectors = 2;
    r->connectors = k;
    return r;
}

void drmModeFreeResources(drmModeResPtr r) {
    free(r);
}

drmModeConnectorPtr drmModeGetConnectorCurrent(int f, uint32_t id) {
    (void)f;
    drmModeConnector *c = NEW(drmModeConnector);
    c->connector_id = id;
    c->connector_type = id == 70 ? DRM_MODE_CONNECTOR_DSI : DRM_MODE_CONNECTOR_HDMIA;
    c->connection = id == 70 || TV ? DRM_MODE_CONNECTED : DRM_MODE_DISCONNECTED;
    c->encoder_id = id == 70 ? 71 : TV ? 81 : 0;
    return c;
}

drmModeConnectorPtr drmModeGetConnector(int f, uint32_t id) {
    return drmModeGetConnectorCurrent(f, id);
}

void drmModeFreeConnector(drmModeConnectorPtr c) {
    free(c);
}

drmModeEncoderPtr drmModeGetEncoder(int f, uint32_t id) {
    (void)f;
    drmModeEncoder *e = NEW(drmModeEncoder);
    e->crtc_id = id == 71 ? 50 : 60;
    return e;
}

void drmModeFreeEncoder(drmModeEncoderPtr e) {
    free(e);
}

drmModeCrtcPtr drmModeGetCrtc(int f, uint32_t id) {
    (void)f;
    drmModeCrtc *c = NEW(drmModeCrtc);
    c->crtc_id = id;
    c->mode_valid = id == 50 || TV;
    c->mode.hdisplay = id == 50 ? SW : 1280;
    c->mode.vdisplay = id == 50 ? SH : 720;
    c->mode.vrefresh = 60;
    return c;
}

void drmModeFreeCrtc(drmModeCrtcPtr c) {
    free(c);
}

int drmSetClientCap(int f, uint64_t a, uint64_t b) {
    (void)f;
    (void)a;
    (void)b;
    return 0;
}

int drmIsMaster(int f) {
    (void)f;
    return 0;
}

int drmDropMaster(int f) {
    (void)f;
    return 0;
}

drmModePlaneResPtr drmModeGetPlaneResources(int f) {
    (void)f;
    drmModePlaneRes *r = NEW(drmModePlaneRes);
    static uint32_t id[12];
    r->count_planes = nl;
    for (int i = 0; i < nl; i++)
        id[i] = L[i].id;
    r->planes = id;
    return r;
}

void drmModeFreePlaneResources(drmModePlaneResPtr r) {
    free(r);
}

static pl *lay(uint32_t id) {
    for (int i = 0; i < nl; i++)
        if (L[i].id == id)
            return &L[i];
    return 0;
}

drmModePlanePtr drmModeGetPlane(int f, uint32_t id) {
    (void)f;
    pl *l = lay(id);
    if (!l)
        return 0;
    drmModePlane *p = NEW(drmModePlane);
    static uint32_t fm[] = {DRM_FORMAT_XRGB8888, DRM_FORMAT_ARGB8888};
    p->count_formats = 2;
    p->formats = fm;
    p->plane_id = id;
    p->crtc_id = l->crtc;
    p->fb_id = l->fb;
    p->possible_crtcs = l->crtcs;
    return p;
}

void drmModeFreePlane(drmModePlanePtr p) {
    free(p);
}

drmModeObjectPropertiesPtr drmModeObjectGetProperties(int f, uint32_t id, uint32_t t) {
    (void)f;
    (void)t;
    pl *l = lay(id);
    drmModeObjectProperties *o = NEW(drmModeObjectProperties);
    if (!l)
        return o;
    static uint32_t p[2] = {1, 2};
    static uint64_t v[2];
    o->count_props = 2;
    o->props = p;
    o->prop_values = v;
    v[0] = l->type;
    v[1] = l->z;
    p[1] = l->fixed ? 3 : 2;
    return o;
}

void drmModeFreeObjectProperties(drmModeObjectPropertiesPtr o) {
    free(o);
}

drmModePropertyPtr drmModeGetProperty(int f, uint32_t id) {
    (void)f;
    drmModePropertyRes *p = NEW(drmModePropertyRes);
    static uint64_t v[2] = {0, 7};
    p->prop_id = id;
    strcpy(p->name, id == 1 ? "type" : "zpos");
    p->count_values = 2;
    p->values = v;
    p->flags = id == 3 ? DRM_MODE_PROP_IMMUTABLE : 0;
    return p;
}

void drmModeFreeProperty(drmModePropertyPtr p) {
    free(p);
}

int drmModeObjectSetProperty(int f, uint32_t id, uint32_t t, uint32_t p, uint64_t v) {
    (void)f;
    (void)t;
    if (p == 2)
        lay(id)->z = v;
    return p == 2 ? 0 : -EINVAL;
}

int drmModeConnectorSetProperty(int f, uint32_t a, uint32_t b, uint64_t v) {
    (void)f;
    (void)a;
    (void)b;
    (void)v;
    return -1;
}

int drmIoctl(int f, unsigned long rq, void *a) {
    (void)f;
    if (rq == DRM_IOCTL_MODE_CREATE_DUMB) {
        struct drm_mode_create_dumb *c = a;
        int k = nb++;
        if (k >= 64)
            return -1;
        c->handle = k;
        c->pitch = ((c->width * 4 + 63) & ~63u);
        c->size = (c->pitch * c->height + 4095) & ~4095ull;
        B[k].off = used;
        B[k].w = c->width;
        B[k].h = c->height;
        B[k].pitch = c->pitch;
        used += c->size;
    } else if (rq == DRM_IOCTL_MODE_MAP_DUMB) {
        struct drm_mode_map_dumb *m = a;
        m->offset = B[m->handle].off;
    }
    return 0;
}

int drmModeAddFB2(int f, uint32_t w, uint32_t h, uint32_t fm, const uint32_t *hd, const uint32_t *p, const uint32_t *o,
                  uint32_t *id, uint32_t fl) {
    (void)f;
    (void)w;
    (void)h;
    (void)fm;
    (void)p;
    (void)o;
    (void)fl;
    *id = hd[0];
    return 0;
}

int drmModeRmFB(int f, uint32_t id) {
    (void)f;
    for (int i = 0; i < nl; i++)
        if (L[i].fb == id)
            L[i].fb = 0;
    return 0;
}

int drmModeSetPlane(int f, uint32_t id, uint32_t crtc, uint32_t fb, uint32_t fl, int32_t x, int32_t y, uint32_t w,
                    uint32_t h, uint32_t a, uint32_t b, uint32_t c, uint32_t d) {
    (void)f;
    (void)fl;
    (void)a;
    (void)b;
    (void)c;
    (void)d;
    pl *l = lay(id);
    if (!l) {
        errno = ENOENT;
        return -1;
    }
    if (!fb) {
        l->fb = 0;
        l->crtc = 0;
        return 0;
    }
    if (l->packed || refuse || (l->crtcs & (crtc == 50 ? 1 : 2)) == 0) {
        errno = EINVAL;
        return -1;
    }
    l->fb = fb;
    l->crtc = crtc;
    l->x = x;
    l->y = y;
    l->w = w;
    l->h = h;
    return 0;
}

int drmWaitVBlank(int f, drmVBlankPtr v) {
    (void)f;
    (void)v;
    usleep(100);
    return 0;
}

/* --- the consoles --- */
enum { SUPER, ADVANCE, ADVANCE11, RETRO, LOONG };

typedef struct {
    const char *name, *es;
    int pad, chip, w, h, turn;
} con;

static const con C[] = {{"R36S / R36H / RG351MP", "rg351mp", SUPER, 3326, 640, 480, 0},
                        {"G350", "g350", SUPER, 3326, 640, 480, 0},
                        {"A10 Mini", "a10mini", SUPER, 3326, 640, 480, 0},
                        {"A10 Mini V4", "a10mini", SUPER, 3326, 640, 480, 2},
                        {"RGB10", "rgb10", ADVANCE11, 3326, 320, 480, 3},
                        {"RGB10 (OGA 1.0 buttons)", "rgb10", ADVANCE, 3326, 320, 480, 3},
                        {"RG353M", "353m", RETRO, 3566, 640, 480, 0},
                        {"RG353V / VS", "353v", RETRO, 3566, 640, 480, 0},
                        {"RG503", "503", RETRO, 3566, 960, 544, 0},
                        {"RGB20 Pro", "rgb20pro", RETRO, 3566, 1024, 768, 0},
                        {"RGB30", "rgb30", RETRO, 3566, 720, 720, 0},
                        {"RK2023", "rk2023", RETRO, 3566, 640, 480, 0},
                        {"Miniloong Pocket 1", "miniloong", LOONG, 3566, 720, 960, 3}};
static int bad;

static void ck(const char *what, int ok) {
    if (!ok) {
        bad++;
        printf("   FAIL %s\n", what);
    }
}

static void bits(uint8_t *k, const int *c, int n) {
    for (int i = 0; i < n; i++)
        k[c[i] / 8] |= 1 << c[i] % 8;
}

static void chip(int which) {
    memset(L, 0, sizeof L);
    nl = 0;
    if (which == 3326) {
        pl a[] = {{30, 3, DRM_PLANE_TYPE_PRIMARY, 0, 0, 0, 0, 0, 0, 0, 0, 0},
                  {34, 3, DRM_PLANE_TYPE_OVERLAY, 0, 1, 0, 0, 0, 0, 0, 0, 0},
                  {38, 3, DRM_PLANE_TYPE_CURSOR, 0, 2, 0, 0, 0, 0, 0, 0, 0}};
        memcpy(L, a, sizeof a);
        nl = 3;
    } else {
        pl a[] = {{57, 3, DRM_PLANE_TYPE_PRIMARY, 0, 0, 0, 0, 0, 0, 0, 0, 0},
                  {71, 3, DRM_PLANE_TYPE_PRIMARY, 0, 1, 0, 0, 0, 0, 0, 0, 0},
                  {85, 3, DRM_PLANE_TYPE_PRIMARY, 0, 2, 0, 0, 0, 0, 0, 0, 0},
                  {99, 3, DRM_PLANE_TYPE_OVERLAY, 0, 3, 0, 0, 0, 0, 0, 0, 0},
                  {113, 3, DRM_PLANE_TYPE_OVERLAY, 1, 4, 0, 0, 0, 0, 0, 0, 0},
                  {127, 3, DRM_PLANE_TYPE_OVERLAY, 1, 5, 0, 0, 0, 0, 0, 0, 0},
                  {141, 3, DRM_PLANE_TYPE_OVERLAY, 1, 6, 0, 0, 0, 0, 0, 0, 0}};
        memcpy(L, a, sizeof a);
        nl = 7;
    }
    L[0].fb = 60;
    L[0].crtc = TV ? 60 : 50;
}

static void none(const char *p) {
    (void)p;
}

static void nset(const char *p, const char *i, const char *v) {
    (void)p;
    (void)i;
    (void)v;
}

/* what the player sees: the shown buffer, turned the way the panel hangs in the case */
static void eye(uint32_t *o) {
    pl *l = 0;
    for (int i = 0; i < nl; i++)
        if (L[i].fb && L[i].fb < 60)
            l = &L[i];
    for (int i = 0; i < LW * LH; i++)
        o[i] = 0xff3a7d44;
    if (!l)
        return;
    uint32_t *m = mmap(0, B[l->fb].pitch * B[l->fb].h, PROT_READ, MAP_SHARED, mem, B[l->fb].off);
    for (int y = 0; y < LH; y++)
        for (int x = 0; x < LW; x++) {
            int px, py;
            switch (H.rotate) {
            case 1:
                px = S.w - 1 - y;
                py = x;
                break;
            case 2:
                px = S.w - 1 - x;
                py = S.h - 1 - y;
                break;
            case 3:
                px = y;
                py = S.h - 1 - x;
                break;
            default:
                px = x;
                py = y;
            }
            px -= l->x;
            py -= l->y;
            if (px < 0 || py < 0 || px >= l->w || py >= l->h)
                continue;
            uint32_t s = m[py * (B[l->fb].pitch / 4) + px], a = s >> 24, d = o[y * LW + x], r = 0;
            for (int q = 0; q < 24; q += 8) {
                uint32_t v = (s >> q & 255) + (d >> q & 255) * (255 - a) / 255;
                r |= (v > 255 ? 255 : v) << q;
            }
            o[y * LW + x] = r | 0xff000000;
        }
}

static void save(const char *dir, const char *n, uint32_t *o) {
    char f[300], s[90];
    CAT(s, "%s", n);
    for (char *q = s; *q; q++)
        if (*q == ' ' || *q == '/')
            *q = '_';
    CAT(f, "%s/con-%s.ppm", dir, s);
    FILE *w = fopen(f, "wb");
    fprintf(w, "P6 %d %d 255\n", LW, LH);
    for (int i = 0; i < LW * LH; i++) {
        fputc(o[i] >> 16, w);
        fputc(o[i] >> 8, w);
        fputc(o[i], w);
    }
    fclose(w);
}

static int one(const con *c, const char *dark, const char *out, int tv, int layers) {
    char es[300], pads[300], nm[80];
    TV = tv;
    SW = c->w;
    SH = c->h;
    memset(&H, 0, sizeof H);
    int all[] = {BTN_SOUTH, BTN_EAST,    BTN_NORTH,     BTN_WEST,      BTN_TL,
                 BTN_TR,    BTN_DPAD_UP, BTN_DPAD_DOWN, BTN_DPAD_LEFT, BTN_DPAD_RIGHT},
        tr[] = {BTN_TL2, BTN_TR2}, hp[] = {BTN_TRIGGER_HAPPY1, BTN_TRIGGER_HAPPY2, BTN_TRIGGER_HAPPY3,
                                           BTN_TRIGGER_HAPPY4, BTN_TRIGGER_HAPPY5, BTN_TRIGGER_HAPPY6},
        re[] = {BTN_SELECT, BTN_START, BTN_MODE, BTN_THUMBL, BTN_THUMBR};
    uint8_t k[96] = {0};
    bits(k, all, 10);
    if (c->pad != ADVANCE)
        bits(k, tr, 2);
    if (c->pad <= ADVANCE11)
        bits(k, hp, 6);
    else
        bits(k, re, c->pad == LOONG ? 4 : 5);
    strcpy(H.pad_name, c->pad == SUPER       ? "GO-Super Gamepad"
                       : c->pad == ADVANCE   ? "GO-Advance Gamepad"
                       : c->pad == ADVANCE11 ? "GO-Advance Gamepad (rev 1.1)"
                                             : "retrogame_joypad");
    CAT(es, "%s/Emulationstation/es_input.cfg.%s", dark, c->es);
    ES[0] = "/nowhere";
    ES[1] = es;
    CAT(pads, "%s/retroarch/configs/controller/*.cfg", dark);
    RAPADS[0] = pads;
    RAPADS[1] = "/nowhere/*";
    buttons(&H, k);
    int want[QB_N] = {BTN_EAST,      BTN_SOUTH,     BTN_NORTH,      BTN_WEST, BTN_DPAD_UP,
                      BTN_DPAD_DOWN, BTN_DPAD_LEFT, BTN_DPAD_RIGHT, BTN_TL,   BTN_TR};
    for (int b = 0; b < 10; b++) {
        CAT(nm, "button %s is %d, not %d", qb_name[b], H.code[b], want[b]);
        ck(nm, H.code[b] == want[b]);
    }
    int sel = c->pad <= ADVANCE11 ? BTN_TRIGGER_HAPPY1 : BTN_SELECT, sta = c->pad == SUPER       ? BTN_TRIGGER_HAPPY2
                                                                           : c->pad == ADVANCE11 ? BTN_TRIGGER_HAPPY6
                                                                                                 : BTN_START;
    if (c->pad == ADVANCE)
        sel = BTN_TRIGGER_HAPPY3, sta = BTN_TRIGGER_HAPPY4;
    CAT(nm, "select is %d, not %d", H.code[QB_SELECT], sel);
    ck(nm, H.code[QB_SELECT] == sel);
    CAT(nm, "start is %d, not %d", H.code[QB_START], sta);
    ck(nm, H.code[QB_START] == sta);
    for (int a = 0; a < QB_N; a++)
        for (int b = 0; b < a; b++)
            if (H.code[a] && H.code[a] == H.code[b]) {
                CAT(nm, "%s and %s are the same button", qb_name[a], qb_name[b]);
                ck(nm, 0);
            }
    ck("Start + X can open it", !pad_combo(&P, &H, COMBO));
    chip(c->chip);
    if (layers == 0)
        for (int i = 1; i < nl; i++)
            L[i].packed = 1;
    H.rotate = c->turn;
    ck("screen found", !scr_open(&S, 0));
    if (S.outside)
        H.rotate = 0;
    scr_probe(&S);
    ck("TV seen as a TV", S.outside == tv);
    if (layers)
        ck("a layer that works was found", S.plane && !lay(S.plane)->packed);
    else
        ck("without a layer: frozen way", !S.plane);
    LW = H.rotate & 1 ? S.h : S.w;
    LH = H.rotate & 1 ? S.w : S.h;
    ck("screen lies on its side the right way", LW >= LH);
    ui_calls u = {none, nset};
    ck("fonts", !ui_init(LW, LH, "fonts", u));
    pan = calloc(ui_width() * LH, 4);
    hudpx = calloc(LW * LH, 4);
    ck("pictures", !remake());
    ui_status st = {"14:32", "78%", 78, 0, 1, 1, 0};
    ui_status_set(&st);
    ui_open();
    ui_fill("quick",
            "H\tBrightness\nS\tbright\t\t61\tsun\nH\tAudio\nS\tvolume\t\t45\tvol\nC\tout\tSound goes "
            "to\t0\tSpeaker,Headphones\nH\tConnections\nG\tquick/wifi\tWi-Fi\tHome\nG\tquick/bt\tBluetooth\tEarbuds\n");
    if (!layers) {
        S.old_fb = 60;
        S.shown = 1;
    } /* there is no game to freeze in this test */
    int64_t t = now_us();
    for (int i = 0; i < 60; i++)
        ui_step(t += 16000);
    K.hud = layers ? 2 : 0;
    ck("panel is shown", !show_panel());
    uint32_t *o = malloc(LW * LH * 4), *want_ = pan;
    eye(o);
    int off = 0, x0 = ui_slide();
    for (int y = 0; y < LH; y += 3)
        for (int x = x0; x < LW; x += 3)
            if (want_[y * ui_width() + x - x0] >> 24 == 255 &&
                (o[y * LW + x] ^ want_[y * ui_width() + x - x0]) & 0xffffff)
                off++;
    CAT(nm, "%d points of the panel are in the wrong place", off);
    ck(nm, !off);
    ck("it sits on the right side", x0 + ui_width() == LW);
    if (layers) {
        int top = 1;
        for (int i = 0; i < nl; i++)
            if (L[i].fb && L[i].id != S.plane && L[i].z >= lay(S.plane)->z)
                top = 0;
        ck("above the game", top);
    }
    char f[90];
    CAT(f, "%s%s%s", c->name, tv ? " TV" : "", layers ? "" : " frozen");
    save(out, f, o);
    if (layers && !tv) {
        up_ = 0;
        scr_hide(&S);
        ck("gone after closing", !lay(S.plane)->fb);
        K.hud = 1;
        ck("numbers shown", !show_hud());
        pl *h = lay(S.plane);
        ck("numbers inside the screen", h->fb && h->x >= 0 && h->y >= 0 && h->x + h->w <= S.w && h->y + h->h <= S.h);
        scr_hide(&S);
        uint32_t was = S.plane;
        lay(was)->fb = 61;
        lay(was)->crtc = S.crtc;
        ready_layer();
        if (c->chip == 3566)
            ck("a game took the layer: another one is used", S.plane && S.plane != was);
        else
            ck("a game took the only layer: frozen way", !S.plane);
        lay(was)->fb = 0;
        S.n_cand = S.n_cand;
        if (!S.plane) {
            ready_layer();
            ck("and it comes back", S.plane == was);
        }
        ck("same screen: no restart", !scr_moved(&S));
        TV = 1;
        ck("TV plugged in is noticed", scr_moved(&S));
    }
    printf("%s %-26s %dx%d turned %d, layer %u of %d%s%s\n", bad ? "BAD" : "ok ", c->name, LW, LH, H.rotate * 90,
           S.plane, S.n_cand, tv ? ", on a TV" : "", layers ? "" : ", no layer free");
    return bad != 0;
}

int main(int n, char **a) {
    if (n < 3)
        return 2;
    int r = 0, k = 0;
    setvbuf(stdout, 0, _IOLBF, 0);
    for (unsigned i = 0; i < sizeof C / sizeof *C; i++)
        for (int m = 0; m < 3; m++) {
            if (m == 1 && C[i].chip != 3566)
                continue;
            fflush(stdout);
            pid_t p = fork();
            if (!p)
                _exit(one(&C[i], a[1], a[2], m == 1, m != 2));
            int st;
            waitpid(p, &st, 0);
            k++;
            if (!WIFEXITED(st) || WEXITSTATUS(st)) {
                r++;
                if (!WIFEXITED(st))
                    printf("BAD %s crashed (%d)\n", C[i].name, WTERMSIG(st));
            }
        }
    printf("%d situations, %d bad\n", k, r);
    return r != 0;
}

/* the clip recorder is not part of these situations */
int drmPrimeHandleToFD(int fd, uint32_t handle, uint32_t flags, int *prime) {
    (void)fd, (void)handle, (void)flags, (void)prime;
    return -1;
}

drmModeFB2Ptr drmModeGetFB2(int fd, uint32_t id) {
    (void)fd, (void)id;
    return 0;
}
void drmModeFreeFB2(drmModeFB2Ptr p) {
    (void)p;
}
int drmCloseBufferHandle(int fd, uint32_t handle) {
    (void)fd, (void)handle;
    return 0;
}
