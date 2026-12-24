#include "ui.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "icons.h"
#define STB_TRUETYPE_IMPLEMENTATION
#define STBTT_STATIC
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-function"
#include "stb_truetype.h"
#pragma GCC diagnostic pop
#define CAT(o, ...) snprintf(o, sizeof o, __VA_ARGS__)

/* the colours of the chosen theme; the first set is the panel's own, the others belong to the Homelab apps */
static struct {
    uint32_t bg, line, sel, fg, soft, grey, accent;
    uint32_t row, rail, card, track, track_sel, note, note_sel, keys, key, toast, ink;
} C_ = {0x0c1118, 0x222a35, 0x3d4450, 0xffffff, 0xb8bcbf, 0x8b929a, 0x1a9fff, 0x1c232d, 0x23272f,
        0x23262e, 0x2a313c, 0x1f252e, 0x9aa1a9, 0xc9ced4, 0x151b24, 0x2b313c, 0x2a303a, 0x0e141b};

#define BG C_.bg
#define LINE C_.line
#define SEL C_.sel
#define FG C_.fg
#define BLUE C_.accent
#define GREY C_.grey
#define SOFT C_.soft
static int W, H, PW;
static float Z = 1;
static uint32_t *P;
static int PP, PH_, PW_; /* target picture */
static int cx0, cy0, cx1, cy1;
#define z(v) ((int)lroundf((v) * Z))

static int rail_h(void) {
    int h = z(54), m = (H - z(90)) / UI_TABS;
    return h < m ? h : m;
} /* all icons fit, also on a small screen */

static void clip(int a, int b, int c, int d) {
    cx0 = a < 0 ? 0 : a;
    cy0 = b < 0 ? 0 : b;
    cx1 = c > PW_ ? PW_ : c;
    cy1 = d > PH_ ? PH_ : d;
}

static inline void dot(int x, int y, uint32_t c, int a) {
    uint32_t *q = P + y * PP + x, d = *q;
    int i = 255 - a; /* premultiplied: over */
    if (a >= 255) {
        *q = 0xff000000 | c;
        return;
    }
    uint32_t rb = (d & 0xff00ff) * i, ag = (d >> 8 & 0xff00ff) * i;
    rb = (rb + 0x800080 + (rb >> 8 & 0xff00ff)) >> 8 & 0xff00ff;
    ag = (ag + 0x800080 + (ag >> 8 & 0xff00ff)) & 0xff00ff00;
    uint32_t s =
        (uint32_t)a << 24 | ((c >> 16 & 255) * a / 255) << 16 | ((c >> 8 & 255) * a / 255) << 8 | ((c & 255) * a / 255);
    *q = rb + ag + s;
}

static void box(int x, int y, int w, int h, uint32_t c, int a) {
    int x1 = x + w, y1 = y + h;
    if (x < cx0)
        x = cx0;
    if (y < cy0)
        y = cy0;
    if (x1 > cx1)
        x1 = cx1;
    if (y1 > cy1)
        y1 = cy1;
    for (; y < y1; y++)
        for (int i = x; i < x1; i++)
            dot(i, y, c, a);
}

static void rbox(float x, float y, float w, float h, float r, uint32_t c, int a) {
    if (r > w / 2)
        r = w / 2;
    if (r > h / 2)
        r = h / 2;
    int X0 = floorf(x), Y0 = floorf(y), X1 = ceilf(x + w), Y1 = ceilf(y + h);
    for (int j = Y0 < cy0 ? cy0 : Y0; j < Y1 && j < cy1; j++) {
        float dy = fabsf(j + .5f - (y + h / 2)) - (h / 2 - r);
        for (int i = X0 < cx0 ? cx0 : X0; i < X1 && i < cx1; i++) {
            float dx = fabsf(i + .5f - (x + w / 2)) - (w / 2 - r);
            float d = dx > 0 && dy > 0 ? sqrtf(dx * dx + dy * dy) - r : (dx > dy ? dx : dy) - r;
            float v = .5f - d;
            if (v <= 0)
                continue;
            dot(i, j, c, v >= 1 ? a : (int)(v * a));
        }
    }
}

/* --- letters --- */
typedef struct {
    unsigned char *ttf;
    stbtt_fontinfo f;
} font;

typedef struct {
    int cp, px, fi;
    short x, y, w, h;
    float adv;
    unsigned char *a;
} glyph;

static font F[3];
static int nf;
static glyph G[2048];
static int asc_[3];

static int load(const char *p) {
    FILE *f = fopen(p, "rb");
    if (!f)
        return -1;
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    rewind(f);
    unsigned char *b = malloc(n);
    if (!b || fread(b, 1, n, f) != (size_t)n) {
        fclose(f);
        free(b);
        return -1;
    }
    fclose(f);
    int o = stbtt_GetFontOffsetForIndex(b, 0);
    if (o < 0 || !stbtt_InitFont(&F[nf].f, b, o)) {
        free(b);
        return -1;
    }
    F[nf].ttf = b;
    int a, d, l;
    stbtt_GetFontVMetrics(&F[nf].f, &a, &d, &l);
    asc_[nf] = a;
    return nf++;
}

static glyph *gl(int cp, int px, int bold) {
    unsigned h = (cp * 31u + px * 7u + bold) % 2048;
    for (int k = 0; k < 24; k++) {
        glyph *g = &G[(h + k) % 2048];
        if (g->adv && g->cp == cp && g->px == px && (g->fi == bold))
            return g;
        if (!g->adv || k == 23) {
            if (g->a)
                stbtt_FreeBitmap(g->a, 0);
            int fi = bold && nf > 1 ? 1 : 0;
            if (!stbtt_FindGlyphIndex(&F[fi].f, cp) && nf > 2 && stbtt_FindGlyphIndex(&F[2].f, cp))
                fi = 2;
            float s = stbtt_ScaleForMappingEmToPixels(&F[fi].f, px);
            int ad, lb, w = 0, hh = 0, xo = 0, yo = 0;
            stbtt_GetCodepointHMetrics(&F[fi].f, cp, &ad, &lb);
            g->a = stbtt_GetCodepointBitmap(&F[fi].f, s, s, cp, &w, &hh, &xo, &yo);
            g->cp = cp;
            g->px = px;
            g->fi = bold;
            g->x = xo;
            g->y = yo;
            g->w = w;
            g->h = hh;
            g->adv = ad * s + .001f;
            return g;
        }
    }
    return 0;
}

static int u8(const char **s) {
    const unsigned char *p = (const unsigned char *)*s;
    int c = *p++;
    if (c >= 0xf0 && p[0] && p[1] && p[2]) {
        c = (c & 7) << 18 | (p[0] & 63) << 12 | (p[1] & 63) << 6 | (p[2] & 63);
        p += 3;
    } else if (c >= 0xe0 && p[0] && p[1]) {
        c = (c & 15) << 12 | (p[0] & 63) << 6 | (p[1] & 63);
        p += 2;
    } else if (c >= 0xc0 && p[0]) {
        c = (c & 31) << 6 | (p[0] & 63);
        p++;
    }
    *s = (const char *)p;
    return c;
}

static float tw(const char *s, int px, int b) {
    float w = 0;
    while (*s) {
        int c = u8(&s);
        glyph *g = gl(c, px, b);
        if (g)
            w += g->adv;
    }
    return w;
}

static void put(float x, int y, const char *s, int px, int b, uint32_t c, int al) {
    while (*s) {
        int cp = u8(&s);
        glyph *g = gl(cp, px, b);
        if (!g)
            continue;
        int X = lroundf(x) + g->x, Y = y + g->y;
        if (g->a)
            for (int j = 0; j < g->h; j++) {
                int yy = Y + j;
                if (yy < cy0 || yy >= cy1)
                    continue;
                for (int i = 0; i < g->w; i++) {
                    int v = g->a[j * g->w + i], xx = X + i;
                    if (v && xx >= cx0 && xx < cx1)
                        dot(xx, yy, c, al == 255 ? v : v * al / 255);
                }
            }
        x += g->adv;
    }
}

/* cut to fit, with ... ; y is the baseline */
static float fit(float x, int y, const char *s, int px, int b, uint32_t c, float max) {
    char t[256];
    CAT(t, "%s", s);
    if (tw(t, px, b) > max) {
        float e = tw("…", px, b);
        const char *p = t;
        float w = 0;
        const char *last = t;
        while (*p) {
            const char *q = p;
            int cp = u8(&q);
            glyph *g = gl(cp, px, b);
            float a = g ? g->adv : 0;
            if (w + a + e > max)
                break;
            w += a;
            p = q;
            last = q;
        }
        size_t n = last - t;
        if (n > sizeof t - 4)
            n = sizeof t - 4;
        strcpy(t + n, "…");
    }
    put(x, y, t, px, b, c, 255);
    return tw(t, px, b);
}

static int wrap(const char *s, int px, float max, int draw, float x, int y, uint32_t c, int lh) {
    char l[260] = "";
    int n = 0;
    const char *p = s;
    while (*p) {
        char w[128];
        size_t k = 0;
        while (*p == ' ')
            p++;
        while (*p && *p != ' ' && k < sizeof w - 1)
            w[k++] = *p++;
        w[k] = 0;
        if (!k)
            break;
        char t[400];
        snprintf(t, sizeof t, "%s%s%s", l, *l ? " " : "", w);
        if (*l && tw(t, px, 0) > max) {
            if (draw)
                put(x, y + n * lh, l, px, 0, c, 255);
            n++;
            CAT(l, "%s", w);
        } else
            CAT(l, "%.255s", t);
    }
    if (*l) {
        if (draw)
            put(x, y + n * lh, l, px, 0, c, 255);
        n++;
    }
    return n;
}

static void icon(const char *nm, float x, float y, float s, uint32_t c) {
    int k = -1;
    for (int i = 0; i < ICONS; i++)
        if (!strcmp(icon_name[i], nm))
            k = i;
    if (k < 0)
        return;
    float r = 48 / s;
    const uint8_t *p = icon_px[k];
    int n = ceilf(s);
#define PX(a, b) (((b) * 48 + (a)) & 1 ? p[((b) * 48 + (a)) / 2] & 15 : p[((b) * 48 + (a)) / 2] >> 4)
    for (int j = 0; j < n; j++)
        for (int i = 0; i < n; i++) {
            int xx = (int)x + i, yy = (int)y + j;
            if (xx < cx0 || xx >= cx1 || yy < cy0 || yy >= cy1)
                continue;
            int a0 = i * r, a1 = (i + 1) * r, b0 = j * r, b1 = (j + 1) * r, t = 0, m = 0;
            if (a1 <= a0)
                a1 = a0 + 1;
            if (b1 <= b0)
                b1 = b0 + 1;
            for (int b = b0; b < b1 && b < 48; b++)
                for (int a = a0; a < a1 && a < 48; a++) {
                    t += PX(a, b);
                    m++;
                }
            if (m && t)
                dot(xx, yy, c, t * 17 / m);
        }
}

/* --- pages --- */
static const char *TAB[UI_TABS][3] = {{"bell", "bell", "Notifications"}, {"homelab", "srv", "Homelab"},
                                      {"game", "pad", "Game"},           {"quick", "gear", "Quick Settings"},
                                      {"perf", "bat", "Performance"},    {"help", "help", "Help"},
                                      {"plugins", "plug", "Plugins"},    {"set", "tune", "Panel settings"}};
/* the Homelab tab stays out of sight for people without a server; the other icons then close the gap */
#define HOMELAB 1
static int home_on, tab = 3;

static int visible(int t) {
    return t != HOMELAB || home_on;
}

static int rail_pos(int t) {
    return t > HOMELAB && !home_on ? t - 1 : t;
}

static ui_page *PG[UI_PAGES];
static int npg;
static char stack_[8][96];
static int depth, rail;
static ui_calls C;
static ui_status ST;
static float slide = 1, slidev;
static int want;
static float hy, hh, ry;
static int hset;
static float pgx, pgy;
static char toast[160];
static int64_t toast_end, last_t, T;
static int held = -1;
static int64_t held_t, held_last;
static float held_acc, sx, sy;
static int64_t sx_t, sy_t;
static float sx_acc, sy_acc;
/* on-screen keyboard */
static int kb, kr, kc, kshift;
static char kid[96], kname[100], ktext[96];
static const char *KEYS[2][4] = {{"1234567890", "qwertyuiop", "asdfghjkl-", "zxcvbnm._@"},
                                 {"!#$%&/()=?", "QWERTYUIOP", "ASDFGHJKL+", "ZXCVBNM,:;"}};

static ui_page *page(const char *id) {
    for (int i = 0; i < npg; i++)
        if (!strcmp(PG[i]->id, id))
            return PG[i];
    ui_page *p;
    if (npg < UI_PAGES) {
        p = PG[npg++] = calloc(1, sizeof *p);
    } else {
        int o = UI_TABS;
        for (int i = UI_TABS; i < npg; i++)
            if (PG[i]->asked < PG[o]->asked)
                o = i;
        p = PG[o];
        memset(p, 0, sizeof *p);
    }
    CAT(p->id, "%s", id);
    for (int i = 0; i < UI_TABS; i++)
        if (!strcmp(id, TAB[i][0]))
            CAT(p->title, "%s", TAB[i][2]);
    return p;
}

static ui_page *cur(void) {
    return page(depth ? stack_[depth - 1] : TAB[tab][0]);
}

static int can(ui_row *r) {
    return r->k != 'H';
}

static void ask(void) {
    ui_page *p = cur();
    p->asked = T;
    if (C.ask)
        C.ask(p->id);
}

static ui_row *sel(void) {
    ui_page *p = cur();
    return p->n && p->sel < p->n && can(&p->r[p->sel]) ? &p->r[p->sel] : 0;
}

static void heights(ui_page *p) {
    int y = z(46), wd = PW - z(56) - z(32);
    for (int i = 0; i < p->n; i++) {
        ui_row *r = &p->r[i];
        int n = *r->note ? wrap(r->note, z(13.5f), wd, 0, 0, 0, 0, 0) * z(17) + z(3) : 0;
        r->h = r->k == 'H'   ? z(35)
               : r->k == 'B' ? z(56)
               : r->k == 'S' ? (*r->name ? z(75) : z(47)) + n
               : r->k == 'T' ? z(45) + n + z(44)
               : r->k == 'V' ? z(78)
                             : z(46) + n;
        r->y = y;
        y += r->h;
    }
    p->offw = y;
}

void ui_fill(const char *id, const char *text) {
    ui_page *p = page(id);
    if (p->loaded && !strncmp(p->text, text, sizeof p->text - 1))
        return;
    char keep[96] = "", kk = 0;
    int olds = p->sel;
    if (p->n && olds < p->n) {
        CAT(keep, "%s", p->r[olds].id);
        kk = p->r[olds].k;
    }
    ui_row *old = malloc(sizeof p->r);
    int on = p->n;
    if (!old)
        return;
    memcpy(old, p->r, sizeof p->r);
    snprintf(p->text, sizeof p->text, "%s", text);
    p->n = 0;
    char *t = strdup(text), *s;
    for (char *l = strtok_r(t, "\n", &s); l && p->n < UI_ROWS; l = strtok_r(0, "\n", &s)) {
        char *f[7] = {"", "", "", "", "", "", ""};
        int n = 0;
        for (char *q = l; q && n < 7;) {
            f[n++] = q;
            q = strchr(q, '\t');
            if (q)
                *q++ = 0;
        }
        if (!strcmp(f[0], "TITLE")) {
            CAT(p->title, "%s", f[1]);
            continue;
        }
        if (f[0][0] == 0 || f[0][1])
            continue;
        ui_row *r = &p->r[p->n];
        memset(r, 0, sizeof *r);
        r->k = *f[0];
        switch (r->k) {
        case 'H':
            CAT(r->name, "%s", f[1]);
            break;
        case 'I':
            CAT(r->name, "%s", f[1]);
            CAT(r->val, "%s", f[2]);
            CAT(r->note, "%s", f[3]);
            break;
        case 'S':
            CAT(r->id, "%s", f[1]);
            CAT(r->name, "%s", f[2]);
            r->v = atoi(f[3]);
            CAT(r->icon, "%s", f[4]);
            CAT(r->note, "%s", f[5]);
            break;
        case 'W':
            CAT(r->id, "%s", f[1]);
            CAT(r->name, "%s", f[2]);
            r->v = atoi(f[3]) != 0;
            CAT(r->note, "%s", f[4]);
            break;
        case 'T':
        case 'C':
            CAT(r->id, "%s", f[1]);
            CAT(r->name, "%s", f[2]);
            r->v = atoi(f[3]);
            for (char *q = f[4]; q && r->n < 12;) {
                char *e = strchr(q, ',');
                if (e)
                    *e++ = 0;
                CAT(r->opt[r->n], "%s", q);
                r->n++;
                q = e;
            }
            if (!r->n)
                continue;
            if (r->v < 0 || r->v >= r->n)
                r->v = 0;
            CAT(r->note, "%s", f[5]);
            break;
        case 'A':
        case 'G':
        case 'K':
            CAT(r->id, "%s", f[1]);
            CAT(r->name, "%s", f[2]);
            CAT(r->val, "%s", f[3]);
            CAT(r->note, "%s", f[4]);
            CAT(r->icon, "%s", f[5]);
            break;
        case 'V':
            CAT(r->id, "%s", f[1]);
            CAT(r->name, "%s", f[2]);
            CAT(r->val, "%s", f[3]);
            CAT(r->note, "%s", f[4]);
            CAT(r->pic, "%s", f[5]);
            break;
        case 'B':
            CAT(r->id, "%s", f[1]);
            CAT(r->name, "%s", f[2]);
            CAT(r->icon, "%s", f[3]);
            CAT(r->val, "%s", f[4]);
            break;
        default:
            continue;
        }
        r->av = r->k == 'S' ? r->v / 100.f : r->k == 'T' ? (r->n > 1 ? (float)r->v / (r->n - 1) : 0) : r->v;
        for (int i = 0; i < on; i++)
            if (old[i].k == r->k && *r->id && !strcmp(old[i].id, r->id)) {
                r->av = old[i].av;
                if (r->k == 'S' && held >= 0 && p == cur() && !strcmp(keep, r->id))
                    r->v = old[i].v;
            }
        p->n++;
    }
    free(t);
    free(old);
    p->sel = -1;
    if (kk)
        for (int i = 0; i < p->n; i++)
            if (p->r[i].k == kk && *keep && !strcmp(p->r[i].id, keep)) {
                p->sel = i;
                break;
            }
    if (p->sel < 0) {
        p->sel = p->loaded && olds < p->n ? olds : 0;
        while (p->sel < p->n && !can(&p->r[p->sel]))
            p->sel++;
        if (p->sel >= p->n) {
            p->sel = 0;
            while (p->sel < p->n - 1 && !can(&p->r[p->sel]))
                p->sel++;
        }
    }
    p->loaded = 1;
    heights(p);
}

/* everything is drawn for 640 x 480 and scaled; size: 0 normal, 1 large, 2 larger */
static void layout(int size) {
    static const float by[] = {1, 1.13f, 1.27f};
    Z = H / 480.f;
    if (W / 640.f < Z)
        Z = W / 640.f;
    if (Z < .8f)
        Z = .8f;
    Z *= by[size < 0 || size > 2 ? 0 : size];
    PW = z(412);
    if (PW > W)
        PW = W;
}

int ui_init(int w, int h, const char *dir, ui_calls c) {
    char p[300];
    C = c;
    W = w;
    H = h;
    layout(0);
    nf = 0;
    CAT(p, "%s/Roboto-Medium.ttf", dir);
    if (load(p) < 0)
        return -1;
    CAT(p, "%s/Roboto-Bold.ttf", dir);
    load(p);
    static const char *jp[] = {"/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
                               "/usr/share/fonts/truetype/droid/DroidSansFallback.ttf",
                               "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                               "/usr/bin/emulationstation/resources/DroidSansFallbackFull.ttf"};
    if (nf > 1)
        for (int i = 0; i < 4 && nf < 3; i++)
            load(jp[i]);
    for (int i = 0; i < UI_TABS; i++)
        page(TAB[i][0]);
    return 0;
}

static void glide(void) {
    hset = 0;
}

/* --- lines that take a while (joining a Wi-Fi): a turning ring and how far it is, on the line itself --- */
#define BUSY_AFTER 250000 /* quick ones never show it */

static struct {
    char page[96], id[96], what[40];
    int64_t since;
} WORK[4];

static int working(const char *page, const char *id) {
    for (int i = 0; i < 4; i++)
        if (WORK[i].since && !strcmp(WORK[i].id, id) && !strcmp(WORK[i].page, page))
            return i;
    return -1;
}

void ui_busy(const char *page, const char *id, const char *what) {
    int i = working(page, id);
    if (!what) {
        if (i >= 0)
            WORK[i].since = 0;
        return;
    }
    for (int k = 0; i < 0 && k < 4; k++)
        if (!WORK[k].since)
            i = k;
    if (i < 0)
        return;
    if (!WORK[i].since) {
        WORK[i].since = T;
        CAT(WORK[i].page, "%s", page);
        CAT(WORK[i].id, "%s", id);
    }
    CAT(WORK[i].what, "%s", what);
}

static void ring(float x, float y, float r) {
    for (int i = 0; i < 8; i++) {
        float a = i * (float)M_PI / 4, d = z(2.3f);
        int lit = (int)(T / 100000 + 8 - i) % 8; /* the brightest dot runs round, the others fade behind it */
        rbox(x + cosf(a) * r - d, y + sinf(a) * r - d, 2 * d, 2 * d, d, BLUE, 255 - lit * 28);
    }
}

static uint32_t mix(uint32_t a, uint32_t b, float part) {
    uint32_t o = 0;
    for (int k = 0; k < 24; k += 8)
        o |= (uint32_t)lroundf((a >> k & 255) * (1 - part) + (b >> k & 255) * part) << k;
    return o;
}

/* theme: a name from the Homelab apps (retro-gui.py has the same list); accent: 0 the theme's own, then the six below
 */
void ui_look(const char *theme, int accent, int size) {
    static const struct {
        const char *name;
        uint32_t bg, surface, raised, text, body, mute, accent;
    } T_[] = {{"orbit", 0x140c0a, 0x241714, 0x30201c, 0xf3e6e2, 0xdccbc6, 0xb6a09a, 0xe06f4d},
              {"copper", 0x0f1115, 0x1a1d24, 0x242832, 0xede6dc, 0xd6cfc4, 0x9a9488, 0xd08a54},
              {"aurora", 0x070b17, 0x101830, 0x18223f, 0xe6ecff, 0xcdd4ee, 0x8e9ac2, 0x3ee0c4},
              {"forest", 0x161a13, 0x20251b, 0x2a3022, 0xe6e1cc, 0xd0cbb6, 0x9b9a80, 0xa8b86a},
              {"sunset", 0x160f12, 0x231920, 0x2e2129, 0xf6e9e4, 0xdecec9, 0xb59c98, 0xff8a5b},
              {"arcade", 0x07060b, 0x110e1a, 0x1a1526, 0xf1ecff, 0xd6d0ec, 0x9c8fc4, 0xff3fd2},
              {"tonal", 0x111418, 0x1d2129, 0x262b33, 0xe3e6ec, 0xccd0d8, 0x9aa3b2, 0xa5c8ff}};

    static const uint32_t own[] = {0x1a9fff, 0xf08a24, 0x3fb84f, 0xe5484d, 0x9b6bff, 0xf062a6};
    static int size_now;
    static __typeof__(C_) first;
    if (!first.fg)
        first = C_;
    C_ = first;
    for (unsigned i = 0; theme && i < sizeof T_ / sizeof *T_; i++)
        if (!strcmp(theme, T_[i].name)) {
            uint32_t bg = T_[i].bg, up = T_[i].raised, fg = T_[i].text;
            C_ = (__typeof__(C_)){.bg = bg,
                                  .line = up,
                                  .sel = mix(up, fg, .13f),
                                  .fg = fg,
                                  .soft = T_[i].body,
                                  .grey = T_[i].mute,
                                  .accent = T_[i].accent,
                                  .row = mix(bg, up, .7f),
                                  .rail = up,
                                  .card = up,
                                  .track = mix(up, fg, .06f),
                                  .track_sel = T_[i].surface,
                                  .note = T_[i].mute,
                                  .note_sel = T_[i].body,
                                  .keys = T_[i].surface,
                                  .key = mix(up, fg, .06f),
                                  .toast = mix(up, fg, .06f),
                                  .ink = bg};
        }
    if (accent > 0 && accent <= 6)
        BLUE = own[accent - 1];
    if (size == size_now)
        return;
    size_now = size;
    layout(size);
    for (int i = 0; i < npg; i++)
        heights(PG[i]);
    ry = rail_pos(tab) * rail_h();
    glide();
}

int ui_width(void) {
    return PW;
}

int ui_is_open(void) {
    return want || slide < 1;
}

int ui_busy_input(void) {
    return kb;
}

void ui_open(void) {
    want = 1;
    kb = 0;
    rail = 0;
    glide();
    ask();
}

void ui_shut(void) {
    want = 0;
    kb = 0;
    held = -1;
    sx = sy = 0;
}

void ui_say(const char *m) {
    CAT(toast, "%s", m);
    toast_end = T + 2600000;
}

void ui_status_set(const ui_status *s) {
    ST = *s;
}

void ui_reload(void) {
    ask();
}

void ui_homelab(int on) {
    if (on == home_on || (!on && tab == HOMELAB && want))
        return;
    home_on = on;
    if (!on && tab == HOMELAB)
        tab = 3;
    ry = rail_pos(tab) * rail_h();
} /* never taken away while someone looks at it */

const char *ui_now(void) {
    return cur()->id;
}

void ui_goto(const char *id) {
    if (depth == 8)
        return;
    CAT(stack_[depth], "%s", id);
    depth++;
    pgx = 1;
    pgy = 0;
    rail = 0;
    glide();
    ask();
}

static void go_tab(int t) {
    int d = t > tab ? 1 : -1;
    if (t < 0)
        t = UI_TABS - 1;
    if (t >= UI_TABS)
        t = 0;
    if (!visible(t))
        t += d;
    tab = t;
    depth = 0;
    pgy = d * .35f;
    pgx = 0;
    glide();
    ask();
}

static void back(void) {
    if (depth) {
        depth--;
        pgx = -1;
        pgy = 0;
        glide();
        ask();
    } else
        ui_shut();
}

static void send(ui_row *r) {
    char v[16];
    CAT(v, "%d", r->v);
    if (C.set)
        C.set(cur()->id, r->id, v);
}

static void change(ui_row *r, int d) {
    int o = r->v;
    if (r->k == 'S') {
        r->v += d;
        if (r->v < 0)
            r->v = 0;
        if (r->v > 100)
            r->v = 100;
    } else if (r->k == 'T') {
        r->v += d > 0 ? 1 : -1;
        if (r->v < 0)
            r->v = 0;
        if (r->v >= r->n)
            r->v = r->n - 1;
    } else if (r->k == 'C')
        r->v = (r->v + (d > 0 ? 1 : r->n - 1)) % r->n;
    else if (r->k == 'W')
        r->v = !r->v;
    if (r->v != o)
        send(r);
}

static int move(int d) {
    ui_page *p = cur();
    if (rail) {
        int t = tab + d;
        if (t >= 0 && t < UI_TABS && !visible(t))
            t += d;
        if (t < 0 || t >= UI_TABS)
            return 0;
        go_tab(t);
        return 1;
    }
    int i = p->sel + d;
    while (i >= 0 && i < p->n && !can(&p->r[i]))
        i += d;
    if (i < 0 || i >= p->n)
        return 0;
    p->sel = i;
    return 1;
}

static void press(void) {
    ui_row *r = sel();
    if (rail) {
        rail = 0;
        return;
    }
    if (!r)
        return;
    if (r->k == 'S')
        return;
    if (working(cur()->id, r->id) >= 0)
        return; /* not twice */
    if (r->k == 'W' || r->k == 'C')
        change(r, 1);
    else if (r->k == 'T') {
        r->v = (r->v + 1) % r->n;
        send(r);
    } else if (r->k == 'G' || r->k == 'B')
        ui_goto(r->id);
    else if (r->k == 'A' || r->k == 'V') {
        if (C.set)
            C.set(cur()->id, r->id, "1");
    } else if (r->k == 'K') {
        kb = 1;
        kr = 1;
        kc = 0;
        kshift = 0;
        *ktext = 0;
        CAT(kid, "%s", r->id);
        CAT(kname, "%s", r->name);
    }
}

/* first press of a direction; hold = repeats come from ui_step */
static int fast(void) {
    ui_row *r = sel();
    return !rail && !kb && r && r->k == 'S';
}

static void kb_key(int k) {
    size_t n = strlen(ktext);
    if (k == UK_UP)
        kr = (kr + 4) % 5;
    if (k == UK_DOWN)
        kr = (kr + 1) % 5;
    if (k == UK_LEFT)
        kc = (kc + 9) % 10;
    if (k == UK_RIGHT)
        kc = (kc + 1) % 10;
    if (k == UK_X && n)
        ktext[n - 1] = 0;
    if (k == UK_Y)
        kshift ^= 1;
    if (k == UK_B) {
        kb = 0;
        return;
    }
    if (k == UK_A) {
        if (kr < 4) {
            if (n < sizeof ktext - 2) {
                ktext[n] = KEYS[kshift][kr][kc];
                ktext[n + 1] = 0;
            }
        } else if (kc < 3)
            kshift ^= 1;
        else if (kc < 6) {
            if (n < sizeof ktext - 2) {
                ktext[n] = ' ';
                ktext[n + 1] = 0;
            }
        } else if (kc < 8) {
            if (n)
                ktext[n - 1] = 0;
        } else {
            kb = 0;
            if (C.set)
                C.set(cur()->id, kid, ktext);
            memset(ktext, 0, sizeof ktext);
        }
    }
}

static void dir(int k, int first) {
    if (kb) {
        kb_key(k);
        return;
    }
    ui_row *r = sel();
    if (k == UK_UP || k == UK_DOWN) {
        if (!move(k == UK_DOWN ? 1 : -1) && first && !rail) {
            ui_page *p = cur();
            int i = k == UK_DOWN ? 0 : p->n - 1;
            while (i >= 0 && i < p->n && !can(&p->r[i]))
                i += k == UK_DOWN ? 1 : -1;
            if (i >= 0 && i < p->n)
                p->sel = i;
        }
        return;
    }
    if (rail) {
        if (k == UK_RIGHT)
            rail = 0;
        return;
    }
    if (k == UK_LEFT) {
        if (r && (r->k == 'S' || r->k == 'T') && (r->v > 0 || !first)) {
            if (r->v > 0)
                change(r, -1);
            return;
        }
        if (!first)
            return;
        if (depth) {
            back();
            return;
        }
        rail = 1;
        return;
    } /* d-pad alone reaches the icons */
    if (r && r->k == 'S') {
        if (first || 1)
            change(r, 1);
    } else if (r && (r->k == 'T' || r->k == 'C'))
        change(r, 1);
    else if (r && first && (r->k == 'W'))
        change(r, 1);
    else if (r && first && (r->k == 'G' || r->k == 'B'))
        ui_goto(r->id);
}

void ui_key(int k, int down) {
    if (!down) {
        if (held == k)
            held = -1;
        return;
    }
    if (!want)
        return;
    if (k <= UK_RIGHT) {
        held = k;
        held_t = held_last = T;
        held_acc = 0;
        dir(k, 1);
        return;
    }
    if (kb) {
        kb_key(k);
        return;
    }
    if (k == UK_A)
        press();
    else if (k == UK_B) {
        if (rail && !depth)
            ui_shut();
        else
            back();
    } else if (k == UK_L)
        go_tab(tab - 1);
    else if (k == UK_R)
        go_tab(tab + 1);
}

void ui_stick(float x, float y) {
    if (!want)
        x = y = 0;
    if (fabsf(x) < .35f)
        x = 0;
    if (fabsf(y) < .35f)
        y = 0;
    if (fabsf(x) > fabsf(y))
        y = 0;
    else
        x = 0;
    if (x && !sx) {
        sx_t = T;
        sx_acc = 0;
        dir(x > 0 ? UK_RIGHT : UK_LEFT, 1);
    }
    if (y && !sy) {
        sy_t = T;
        sy_acc = 0;
        dir(y > 0 ? UK_DOWN : UK_UP, 1);
    }
    sx = x;
    sy = y;
}

/* the longer it is held, the faster it goes: a slider from 12 to 130 points a second, a list from 6 to 22 lines */
static void hold(int k, int64_t since, float *acc, float dt, float force) {
    float s = (T - since) / 1e6f - .3f;
    if (s < 0)
        return;
    int sl = fast() && (k == UK_LEFT || k == UK_RIGHT);
    ui_row *r = sel();
    if (!sl && (k == UK_LEFT || k == UK_RIGHT) && !kb && !(r && r->k == 'T'))
        return;
    float v = sl ? 12 + s * s * 45 : 6 + s * 6;
    float top = sl ? 130 : r && r->k == 'T' && (k == UK_LEFT || k == UK_RIGHT) ? 4 : rail ? 7 : 22;
    if (v > top)
        v = top;
    *acc += v * force * dt;
    int n = *acc;
    *acc -= n;
    if (sl && n) {
        change(r, k == UK_RIGHT ? n : -n);
        return;
    }
    while (n-- > 0)
        dir(k, 0);
}

static int ease(float *a, float to, float dt, float sp, float eps) {
    float d = to - *a;
    if (fabsf(d) < eps) {
        *a = to;
        return 0;
    }
    *a += d * (1 - expf(-sp * dt));
    return 1;
}

int ui_step(int64_t now) {
    float dt = last_t ? (now - last_t) / 1e6f : .016f;
    if (dt > .05f)
        dt = .05f;
    last_t = now;
    T = now;
    int m = 0;
    if (want) {
        if (held >= 0) {
            hold(held, held_t, &held_acc, dt, 1);
            m = 1;
        }
        if (sx) {
            hold(sx > 0 ? UK_RIGHT : UK_LEFT, sx_t, &sx_acc, dt, .4f + .6f * fabsf(sx));
            m = 1;
        }
        if (sy) {
            hold(sy > 0 ? UK_DOWN : UK_UP, sy_t, &sy_acc, dt, .4f + .6f * fabsf(sy));
            m = 1;
        }
    }
    for (int i = 0; i < 4; i++)
        m |= WORK[i].since && want && now - WORK[i].since > BUSY_AFTER && !strcmp(WORK[i].page, cur()->id);
    m |= ease(&slide, want ? 0 : 1, dt, want ? 17 : 20, .003f);
    m |= ease(&pgx, 0, dt, 16, .004f);
    m |= ease(&pgy, 0, dt, 16, .004f);
    ui_page *p = cur();
    ui_row *r = sel();
    float body = H - z(82), ty = 0, th = 0;
    if (r) {
        ty = r->y;
        th = r->h;
        float to = p->off, lo = r->y - z(44), hi = r->y + r->h + z(46) - body;
        int first = p->sel;
        for (int i = 0; i < p->sel; i++)
            if (can(&p->r[i]))
                first = -1;
        if (first >= 0)
            lo = 0;
        static ui_page *lp;
        static float goal;
        if (lp != p) {
            lp = p;
            goal = p->off;
        }
        if (goal < hi)
            goal = hi;
        if (goal > lo)
            goal = lo;
        float max = p->offw - body + z(8);
        if (goal > max)
            goal = max;
        if (goal < 0)
            goal = 0;
        (void)to;
        m |= ease(&p->off, goal, dt, 18, .4f);
        if (!hset) {
            hy = ty;
            hh = th;
            hset = 1;
            m = 1;
        }
        m |= ease(&hy, ty, dt, 24, .4f);
        m |= ease(&hh, th, dt, 24, .4f);
    }
    m |= ease(&ry, rail_pos(tab) * rail_h(), dt, 24, .4f);
    for (int i = 0; i < p->n; i++) {
        ui_row *q = &p->r[i];
        float to = q->k == 'S' ? q->v / 100.f : q->k == 'T' ? (q->n > 1 ? (float)q->v / (q->n - 1) : 0) : q->v;
        if (q->k == 'S' || q->k == 'T' || q->k == 'W')
            m |= ease(&q->av, to, dt, 26, .003f);
    }
    if (toast_end) {
        if (now > toast_end)
            toast_end = 0;
        m |= toast_end == 0 || toast_end - now < 250000 || toast_end - now > 2400000;
    }
    (void)slidev;
    return m;
}

int ui_slide(void) {
    return W - PW + (int)lroundf(slide * PW);
}

static void track(float x, float y, float w, float v, int s) {
    rbox(x, y - z(3.5f), w, z(7), z(3.5f), s ? C_.track_sel : C_.track, 255);
    rbox(x, y - z(3.5f), w * v, z(7), z(3.5f), BLUE, 255);
    rbox(x + w * v - z(11.5f), y - z(11.5f), z(23), z(23), z(12), FG, 255);
}

/* the small picture of a V line; the few last ones are kept */
static const uint32_t *small(const char *file) {
    static struct {
        char file[64];
        uint32_t px[UI_PIC_W * UI_PIC_H];
        int ok;
    } K[14];
    static int next;
    for (int i = 0; i < 14; i++)
        if (!strcmp(K[i].file, file))
            return K[i].ok ? K[i].px : 0;
    int i = next++ % 14;
    CAT(K[i].file, "%s", file);
    FILE *f = fopen(file, "rbe");
    K[i].ok = f && fread(K[i].px, sizeof K[i].px, 1, f) == 1;
    if (f)
        fclose(f);
    return K[i].ok ? K[i].px : 0;
}

static void draw_small(const char *file, int x, int y, int w, int h) {
    const uint32_t *p = *file ? small(file) : 0;
    float r = z(6);
    rbox(x, y, w, h, r, C_.card, 255);
    for (int j = 0; p && j < h; j++)
        for (int i = 0; i < w; i++) {
            float dx = i < r ? r - i - .5f : i >= w - r ? i + .5f - (w - r) : 0,
                  dy = j < r ? r - j - .5f : j >= h - r ? j + .5f - (h - r) : 0, a = r + .5f - sqrtf(dx * dx + dy * dy);
            float u = fmaxf(0, (i + .5f) * UI_PIC_W / w - .5f), v = fmaxf(0, (j + .5f) * UI_PIC_H / h - .5f);
            int X = u, Y = v, X1 = X + (X < UI_PIC_W - 1), Y1 = Y + (Y < UI_PIC_H - 1);
            float fu = u - X, fv = v - Y;
            uint32_t q[4] = {p[Y * UI_PIC_W + X], p[Y * UI_PIC_W + X1], p[Y1 * UI_PIC_W + X], p[Y1 * UI_PIC_W + X1]}, c = 0;
            for (int s = 0; s < 24; s += 8)
                c |= (uint32_t)((q[0] >> s & 255) * (1 - fu) * (1 - fv) + (q[1] >> s & 255) * fu * (1 - fv) +
                                (q[2] >> s & 255) * (1 - fu) * fv + (q[3] >> s & 255) * fu * fv)
                     << s;
            dot(x + i, y + j, c, a >= 1 ? 255 : a <= 0 ? 0 : a * 255);
        }
}

static void row(ui_row *r, float x0, float y, int s) {
    int x = x0 + z(16), w = PW - z(56) - z(32), px = z(18), base = y + z(29);
    uint32_t note = s ? C_.note_sel : C_.note;
    float right = x + w;
    if (r->k == 'H') {
        char u[100];
        int i = 0;
        for (; r->name[i] && i < 99; i++)
            u[i] = r->name[i] >= 'a' && r->name[i] <= 'z' ? r->name[i] - 32 : r->name[i];
        u[i] = 0;
        put(x, y + z(26), u, z(13.5f), 1, GREY, 255);
        return;
    }
    if (r->k == 'B') {
        rbox(x0 + z(14), y + z(5), PW - z(56) - z(28), z(46), z(9), s ? FG : C_.card, 255);
        uint32_t c = s ? C_.ink : FG;
        icon(r->icon, x0 + z(29), y + z(17), z(23), c);
        float rw = *r->val ? tw(r->val, z(14.5f), 0) : 0;
        put(right - z(12) - rw, y + z(34), r->val, z(14.5f), 0, s ? 0x4a5059 : C_.note, 255);
        fit(x0 + z(66), y + z(35), r->name, px, 0, c, w - z(64) - rw);
        return;
    }
    box(x0, y + r->h - 1, PW - z(56), 1, C_.row, 255);
    if (r->k == 'V') {
        draw_small(r->pic, x, y + z(7), z(84), z(63));
        fit(x + z(98), y + z(35), r->name, px, 0, FG, w - z(98));
        fit(x + z(98), y + z(55), r->note, z(13.5f), 0, note, w - z(98));
        return;
    }
    if (r->k == 'S') {
        float ty = y + z(23);
        if (*r->name) {
            char v[8];
            CAT(v, "%d%%", r->v);
            float vw = tw(v, z(16), 0);
            put(right - vw, base, v, z(16), 0, SOFT, 255);
            fit(x, base, r->name, px, 0, FG, w - vw - z(10));
            ty = y + z(53);
        }
        icon(r->icon, x, ty - z(11.5f), z(23), FG);
        track(x + z(38), ty, w - z(40), r->av, s);
        if (*r->note)
            wrap(r->note, z(13.5f), w, 1, x, ty + z(27), note, z(17));
        return;
    }
    int job = working(cur()->id, r->id);
    if (job >= 0 && T - WORK[job].since < BUSY_AFTER)
        job = -1;
    if (r->k == 'W') {
        float a = r->av;
        uint32_t c = a > .5f ? BLUE : 0x464d58;
        rbox(right - z(46), y + z(10), z(46), z(25), z(13), c, 255);
        rbox(right - z(46) + a * z(21), y + z(10), z(25), z(25), z(13), FG, 255);
        if (job >= 0)
            ring(right - z(64), y + z(22), z(8));
        fit(x, base, r->name, px, 0, FG, w - z(job >= 0 ? 86 : 58));
    } else if (r->k == 'T') {
        fit(x, base, r->name, px, 0, FG, w);
        int n = *r->note ? wrap(r->note, z(13.5f), w, 0, 0, 0, 0, 0) * z(17) + z(3) : 0;
        float ty = y + z(54) + n, tx = x + z(12), tw_ = w - z(24);
        track(tx, ty, tw_, r->av, s);
        for (int i = 0; i < r->n; i++) {
            float q = tw(r->opt[i], z(11.5f), 1), c = tx + (r->n > 1 ? tw_ * i / (r->n - 1) : 0) - q / 2;
            put(c, ty + z(25), r->opt[i], z(11.5f), 1, i == r->v ? FG : SOFT, 255);
        }
    } else {
        char v[100];
        float ex = r->k == 'G' || r->k == 'C' ? z(16) : 0;
        CAT(v, "%s", job >= 0 ? WORK[job].what : r->k == 'C' ? r->opt[r->v] : r->val);
        if (job >= 0) {
            ex = z(28);
            ring(right - z(9), y + z(22), z(8));
        }
        float max = w * .55f, vw = tw(v, z(16), 0);
        if (vw > max)
            vw = max;
        if (*v)
            fit(right - ex - vw, base, v, z(16), 0, r->k == 'C' && s ? FG : SOFT, max);
        if (ex && job < 0)
            icon("chev", right - z(15), y + z(14), z(18), SOFT);
        float in = 0;
        if (*r->icon) { /* belongs to the line above it */
            in = z(32);
            icon(r->icon, x + z(6), y + z(13), z(19), s ? FG : SOFT);
        }
        fit(x + in, base, r->name, px, 0, *r->icon && !s && !*r->val ? SOFT : FG, w - vw - ex - z(12) - in);
    }
    if (*r->note)
        wrap(r->note, z(13.5f), w, 1, x, y + z(47), note, z(17));
}

static void keyboard(void) {
    int top = H - z(40) - z(270), w = PW;
    box(0, top, w, z(270), C_.keys, 255);
    box(0, top, w, 1, LINE, 255);
    put(z(16), top + z(26), kname, z(14), 1, GREY, 255);
    char t[100];
    CAT(t, "%s_", ktext);
    const char *s = t;
    while (tw(s, z(19), 0) > w - z(32))
        u8(&s);
    rbox(z(12), top + z(36), w - z(24), z(38), z(7), BG, 255);
    put(z(20), top + z(62), s, z(19), 0, FG, 255);
    float cw = (w - z(24)) / 10.f, ch = z(37);
    for (int r = 0; r < 4; r++)
        for (int c = 0; c < 10; c++) {
            float x = z(12) + c * cw, y = top + z(80) + r * ch;
            int on = r == kr && c == kc;
            rbox(x + 2, y + 2, cw - 4, ch - 4, z(6), on ? FG : C_.key, 255);
            char k[2] = {KEYS[kshift][r][c], 0};
            put(x + (cw - tw(k, z(18), 0)) / 2, y + z(25), k, z(18), 0, on ? C_.ink : FG, 255);
        }

    static const struct {
        int a, b;
        const char *n;
    } B[] = {{0, 3, "ABC / abc"}, {3, 6, "Space"}, {6, 8, "Delete"}, {8, 10, "Done"}};

    for (int i = 0; i < 4; i++) {
        float x = z(12) + B[i].a * cw, bw = (B[i].b - B[i].a) * cw, y = top + z(80) + 4 * ch;
        int on = kr == 4 && kc >= B[i].a && kc < B[i].b;
        rbox(x + 2, y + 2, bw - 4, ch - 4, z(6), on ? FG : i == 3 ? BLUE : C_.key, 255);
        put(x + (bw - tw(B[i].n, z(14), 0)) / 2, y + z(24), B[i].n, z(14), 0, on ? C_.ink : FG, 255);
    }
}

static float btn(float x, const char *b, const char *t, int y) {
    float w = tw(t, z(13), 1);
    x -= w;
    put(x, y + z(5), t, z(13), 1, SOFT, 255);
    float bw = tw(b, z(13), 1) + z(12);
    if (bw < z(22))
        bw = z(22);
    x -= bw + z(8);
    rbox(x, y - z(11), bw, z(22), z(11), FG, 255);
    put(x + (bw - tw(b, z(13), 1)) / 2, y + z(5), b, z(13), 1, BG, 255);
    return x - z(14);
}

void ui_draw(uint32_t *px, int pitch) {
    P = px;
    PP = pitch;
    PW_ = PW;
    PH_ = H;
    clip(0, 0, PW, H);
    uint32_t bg = 0xf2000000 | ((BG >> 16 & 255) * 0xf2 / 255) << 16 | ((BG >> 8 & 255) * 0xf2 / 255) << 8 |
                  ((BG & 255) * 0xf2 / 255);
    for (int y = 0; y < H; y++) {
        uint32_t *q = P + y * PP;
        for (int x = 0; x < PW; x++)
            q[x] = bg;
    }
    int rl = z(56), tp = z(42), ft = H - z(40);
    ui_page *p = cur();
    clip(rl, tp, PW, ft);
    float ox = rl + pgx * (PW - rl) * .45f, oy = tp - p->off + pgy * (H - z(82)) * .35f;
    if (p->n && hset) {
        int k = rail ? 110 : 255;
        ui_row *r = sel();
        if (r)
            box(ox, oy + hy, PW - rl, lroundf(hh), r->k == 'B' && hh > 0 ? C_.card : SEL, k);
    }
    char t[80];
    CAT(t, "%s", p->title);
    if (depth)
        icon("back", ox + z(10), oy + z(14), z(22), FG);
    fit(ox + (depth ? z(34) : z(16)), oy + z(33), t, z(23), 1, FG, PW - rl - z(50));
    if (!p->loaded)
        put(ox + z(16), oy + z(78), "One moment…", z(17), 0, GREY, 255);
    else if (!p->n)
        put(ox + z(16), oy + z(78), "Nothing here yet.", z(17), 0, GREY, 255);
    for (int i = 0; i < p->n; i++) {
        ui_row *r = &p->r[i];
        float y = oy + r->y;
        if (y + r->h < tp || y > ft)
            continue;
        row(r, ox, y, i == p->sel && !rail);
    }
    if (p->offw > ft - tp + z(10)) {
        float bh = (float)(ft - tp) * (ft - tp) / p->offw, by = tp + p->off * (ft - tp) / p->offw;
        rbox(PW - z(5), by, z(3), bh, z(2), GREY, 255);
    }
    clip(0, 0, PW, H);
    box(0, tp - 1, PW, 1, LINE, 255);
    box(rl - 1, tp, 1, ft - tp, LINE, 255);
    box(0, ft, PW, 1, LINE, 255);
    /* icons down the side; the marker glides, a white edge shows when the d-pad is there */
    int rh = rail_h();
    box(0, tp + z(4) + ry, rl - 1, rh, rail ? SEL : C_.rail, 255);
    if (rail)
        rbox(0, tp + z(4) + ry + rh * .15f, z(4), rh * .7f, z(2), FG, 255);
    for (int i = 0; i < UI_TABS; i++) {
        if (!visible(i))
            continue;
        int y = tp + z(4) + rail_pos(i) * rh;
        icon(TAB[i][1], z(15), y + (rh - z(25)) / 2, z(25), i == tab ? FG : GREY);
        if (!i && ST.news)
            rbox(z(36), y + rh / 2 - z(17), z(9), z(9), z(5), BLUE, 255);
    }
    float x = PW - z(16) - z(25);
    rbox(x, z(8), z(25), z(25), z(4), BLUE, 255);
    put(x + (z(25) - tw("H", z(15), 1)) / 2, z(26), "H", z(15), 1, FG, 255);
    x -= z(14) + tw(ST.time, z(17), 0);
    put(x, z(27), ST.time, z(17), 0, FG, 255);
    x -= z(14) + z(25);
    icon("bat", x, z(8), z(25), ST.charging ? 0x7dff8a : ST.pct >= 0 && ST.pct <= 15 ? 0xff6b5e : FG);
    if (ST.pct >= 0 && !ST.charging)
        box(x + z(5.5f), z(18), z(8) * ST.pct / 100, z(5), FG, 200);
    x -= z(8) + tw(ST.bat, z(17), 0);
    put(x, z(27), ST.bat, z(17), 0, FG, 255);
    if (ST.wifi) {
        x -= z(14) + z(21);
        icon("wifi", x, z(10), z(21), FG);
    }
    if (ST.ear) {
        x -= z(12) + z(20);
        icon("ear", x, z(10), z(20), FG);
    }
    float fx = PW - z(14);
    int fy = H - z(20);
    if (kb) {
        fx = btn(fx, "B", "CANCEL", fy);
        fx = btn(fx, "X", "DELETE", fy);
        btn(fx, "Y", "ABC", fy);
    } else {
        fx = btn(fx, "B", depth ? "BACK" : "CLOSE", fy);
        ui_row *r = sel();
        if (rail)
            btn(fx, "A", "OPEN", fy);
        else if (r && r->k != 'I' && r->k != 'S')
            btn(fx, "A", "SELECT", fy);
    }
    if (kb)
        keyboard();
    if (toast_end) {
        float a = (toast_end - T) / 250000.f;
        if (a > 1)
            a = 1;
        if (a < 0)
            a = 0;
        float w = PW - z(28);
        int n = wrap(toast, z(16), w - z(34), 0, 0, 0, 0, 0);
        if (n > 3)
            n = 3;
        float h = z(18) + n * z(20), y = ft - z(10) - h + (1 - a) * z(20);
        rbox(z(14), y, w, h, z(6), C_.toast, 255 * a);
        rbox(z(14), y, z(4), h, z(2), BLUE, 255 * a);
        if (a > .6f)
            wrap(toast, z(16), w - z(34), 1, z(30), y + z(24), FG, z(20));
    }
}

/* --- over the game: a message, the frame rate alone, or a thin bar along the top like on the Steam Deck --- */
void ui_hud_size(int l, int *w, int *h) {
    *w = !l ? z(330) : l == 1 ? z(74) : W;
    *h = !l ? z(27) : z(21);
    if (*w > W)
        *w = W;
}

static uint32_t hud_colour(const char *name) {
    static const struct {
        const char *name;
        uint32_t c;
    } HC[] = {{"FPS", 0xff5b5b}, {"CPU", 0x3fb8ff}, {"GPU", 0x5bd66a}, {"RAM", 0xe05bd0}, {"BATT", 0xff8a4c}};

    for (unsigned i = 0; i < sizeof HC / sizeof *HC; i++)
        if (!strcmp(HC[i].name, name))
            return HC[i].c;
    return 0xffffff;
}

void ui_hud(uint32_t *px, int pitch, int l, char t[][2][48], int n) {
    int w, h;
    ui_hud_size(l, &w, &h);
    P = px;
    PP = pitch;
    PW_ = w;
    PH_ = h;
    clip(0, 0, w, h);
    for (int y = 0; y < h; y++)
        memset(P + y * PP, 0, w * 4);
    if (l < 2) {
        float f = z(l ? 14 : 15), len = tw(t[0][1], f, 1) + z(16);
        rbox(0, 0, len < w ? len : w, h, l ? 0 : z(5), 0x000000, 175);
        put(z(8), h - z(l ? 6 : 8), t[0][1], f, 1, 0xffffff, 255);
        return;
    }
    rbox(0, 0, w, h, 0, 0x000000, 175);
    float f = z(12.5f), gap = z(11), in = z(4), len;
    for (;;) { /* smaller letters first; when that is not enough the last ones are left out */
        len = 0;
        for (int i = 0; i < n; i++)
            len += (*t[i][0] ? tw(t[i][0], f, 1) + in : 0) + tw(t[i][1], f, 1) + (i ? gap : 0);
        if (len <= w - z(16) || n < 2)
            break;
        if (f > z(10.5f))
            f -= z(.5f);
        else
            n--;
    }
    float x = z(8), y = h - z(6), more = n > 1 ? (w - z(16) - len) / (n - 1) : 0;
    if (more > z(22))
        more = z(22);
    for (int i = 0; i < n; i++) {
        if (i) {
            x += (gap + more) / 2;
            box(x, z(5), 1, h - z(10), 0xffffff, 70);
            x += (gap + more) / 2;
        }
        if (*t[i][0]) {
            put(x, y, t[i][0], f, 1, hud_colour(t[i][0]), 255);
            x += tw(t[i][0], f, 1) + in;
        }
        put(x, y, t[i][1], f, 1, 0xffffff, 255);
        x += tw(t[i][1], f, 1);
    }
}
