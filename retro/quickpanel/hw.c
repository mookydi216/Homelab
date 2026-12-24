#include "qp.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <glob.h>
#include <dirent.h>
#include <sys/ioctl.h>
#include <linux/input.h>
const char *qb_name[QB_N] = {"A",  "B",  "X",  "Y",  "UP", "DOWN",   "LEFT",  "RIGHT", "L1",
                             "R1", "L2", "R2", "L3", "R3", "SELECT", "START", "FN"};
/* the same button's name in RetroArch's pad files, which dArkOS ships for every console it supports */
static const char *ra_name[QB_N] = {"a", "b",  "x",  "y",  "up", "down",   "left",  "right",      "l",
                                    "r", "l2", "r2", "l3", "r3", "select", "start", "menu_toggle"};
static const int usual[QB_N] = {BTN_EAST,      BTN_SOUTH,      BTN_NORTH,  BTN_WEST,  BTN_DPAD_UP, BTN_DPAD_DOWN,
                                BTN_DPAD_LEFT, BTN_DPAD_RIGHT, BTN_TL,     BTN_TR,    BTN_TL2,     BTN_TR2,
                                BTN_THUMBL,    BTN_THUMBR,     BTN_SELECT, BTN_START, BTN_MODE};

int rd(const char *p, char *b, size_t n) {
    int f = open(p, O_RDONLY | O_CLOEXEC);
    if (f < 0) {
        b[0] = 0;
        return -1;
    }
    ssize_t r = read(f, b, n - 1);
    close(f);
    if (r < 0)
        r = 0;
    b[r] = 0;
    char *e = strchr(b, '\n');
    if (e)
        *e = 0;
    return (int)strlen(b);
}

/* a radio's own switch in the kernel; dArkOS has no rfkill program. type: "wlan" or "bluetooth" */
int radio_block(const char *type, int block) {
    glob_t g;
    int n = 0;
    if (glob("/sys/class/rfkill/rfkill*/type", 0, 0, &g))
        return 0;
    for (size_t i = 0; i < g.gl_pathc; i++) {
        char b[24], p[160];
        if (rd(g.gl_pathv[i], b, sizeof b) <= 0 || strcmp(b, type))
            continue;
        snprintf(p, sizeof p, "%.*s/soft", (int)(strrchr(g.gl_pathv[i], '/') - g.gl_pathv[i]), g.gl_pathv[i]);
        int f = open(p, O_WRONLY | O_CLOEXEC);
        if (f >= 0) {
            n += write(f, block ? "1" : "0", 1) == 1;
            close(f);
        }
    }
    globfree(&g);
    return n;
}

long rdl(const char *p, long none) {
    char b[64];
    return rd(p, b, sizeof b) > 0 ? strtol(b, 0, 10) : none;
}

int wr(const char *p, const char *v) {
    int f = open(p, O_WRONLY | O_CLOEXEC | O_TRUNC);
    if (f < 0)
        return -errno;
    int r = write(f, v, strlen(v)) < 0 ? -errno : 0;
    close(f);
    return r;
}

#define CAT(o, ...) snprintf(o, sizeof o, __VA_ARGS__)

static void freqs(qp_freq *f, const char *dir, int cpu) {
    char p[256], b[512];
    memset(f, 0, sizeof *f);
    CAT(f->dir, "%s", dir);
    CAT(p, "%s/%s", dir, cpu ? "scaling_governor" : "governor");
    rd(p, f->gov, sizeof f->gov);
    CAT(p, "%s/%s", dir, cpu ? "scaling_cur_freq" : "cur_freq");
    f->cur = rdl(p, 0);
    CAT(p, "%s/%s", dir, cpu ? "scaling_min_freq" : "min_freq");
    f->min = rdl(p, 0);
    CAT(p, "%s/%s", dir, cpu ? "scaling_max_freq" : "max_freq");
    f->max = rdl(p, 0);
    CAT(p, "%s/%s", dir, cpu ? "scaling_available_frequencies" : "available_frequencies");
    rd(p, b, sizeof b);
    for (char *t = strtok(b, " "); t && f->n < 24; t = strtok(0, " ")) {
        long v = atol(t);
        int i = f->n;
        while (i > 0 && f->avail[i - 1] > v) {
            f->avail[i] = f->avail[i - 1];
            i--;
        }
        f->avail[i] = v;
        f->n++;
    }
    if (cpu) { /* the kernel keeps these apart by itself */
        CAT(p, "%s/scaling_boost_frequencies", dir);
        *b = 0;
        rd(p, b, sizeof b);
        for (char *t = strtok(b, " "); t && f->n_extra < 4; t = strtok(0, " "))
            if (atol(t) > 0)
                f->extra[f->n_extra++] = atol(t);
        if (f->n_extra == 2 && f->extra[0] > f->extra[1]) {
            long v = f->extra[0];
            f->extra[0] = f->extra[1];
            f->extra[1] = v;
        }
        return;
    }
    char note[400] = "", *g; /* {"file": …, "gpu": the highest normal speed, …} */
    if (!strstr(dir, "gpu") || rd("/etc/quickpanel-speeds", note, sizeof note) < 1 || !(g = strstr(note, "\"gpu\": ")))
        return;
    long top = atol(g + 7);
    while (top > 0 && f->n > 1 && f->avail[f->n - 1] > top && f->n_extra < 4)
        f->extra[f->n_extra++] = f->avail[--f->n];
    if (f->n_extra && f->max > top)
        f->max = top;
}

#define BIT(a, n) ((a)[(n) / 8] >> ((n) % 8) & 1)

static int pad_score(int fd, uint8_t *k) {
    memset(k, 0, 96);
    if (ioctl(fd, EVIOCGBIT(EV_KEY, 96), k) < 0)
        return 0;
    int s = BIT(k, BTN_SOUTH) + BIT(k, BTN_EAST) + BIT(k, BTN_TL) + BIT(k, BTN_TR);
    if (s < 4) {
        int n = 0;
        for (int c = BTN_JOYSTICK; c < BTN_DIGI; c++)
            n += BIT(k, c);
        return n >= 8;
    } /* an odd pad, only when there is no better one */

    char ph[64] = "";
    ioctl(fd, EVIOCGPHYS(sizeof ph), ph);
    return s + (strstr(ph, "usb") || strstr(ph, ":") ? 0 : 4);
} /* built-in pad before a plugged-in one */

/* The menu's own button list names every button of the built-in pad right. RetroArch's files do not always: for the
 * "GO-Super Gamepad" (R36S/R36H, RG351MP, A10 Mini, G350) A has R3's number, and for the RGB10 Start has L3's. So: menu
 * first, then the usual key codes, then RetroArch. */
static const char *ES[] = {"/home/ark/.emulationstation/es_input.cfg", "/etc/emulationstation/es_input.cfg"};
static const char *RAPADS[] = {"/home/ark/.config/retroarch/autoconfig/udev/*.cfg",
                               "/opt/retroarch/autoconfig/udev/*.cfg"};

static int same_name(const char *a, const char *b) {
    for (;;) {
        while (*a == ' ')
            a++;
        while (*b == ' ')
            b++;
        if (*a != *b)
            return 0;
        if (!*a)
            return 1;
        a++;
        b++;
    }
} /* the RGB10's has two spaces in one place, one in the other */

static int attr(const char *l, const char *key, char *o, size_t n) {
    char w[32];
    CAT(w, " %s=\"", key);
    const char *s = strstr(l, w);
    if (!s)
        return -1;
    s += strlen(w);
    size_t i = 0;
    while (*s && *s != '"' && i < n - 1)
        o[i++] = *s++;
    o[i] = 0;
    return 0;
}

static int menu_buttons(qp_hw *h, const uint8_t *k) {
    static const char *const nm[QB_N] = {"a",
                                         "b",
                                         "x",
                                         "y",
                                         "up",
                                         "down",
                                         "left",
                                         "right",
                                         "leftshoulder",
                                         "rightshoulder",
                                         "lefttrigger",
                                         "righttrigger",
                                         "leftthumb",
                                         "rightthumb",
                                         "select",
                                         "start",
                                         0};
    int idx[768], n = 0;
    for (int c = BTN_JOYSTICK; c < KEY_MAX; c++)
        if (BIT(k, c))
            idx[n++] = c;
    for (int c = 0; c < BTN_JOYSTICK; c++)
        if (BIT(k, c))
            idx[n++] = c; /* SDL counts them in this order */
    for (int q = 0; q < 2; q++) {
        FILE *f = fopen(ES[q], "re");
        char l[512], v[96], t[16];
        int mine = 0, got = 0;
        if (!f)
            continue;
        while (fgets(l, sizeof l, f)) {
            if (strstr(l, "<inputConfig"))
                mine = !got && !attr(l, "deviceName", v, sizeof v) && same_name(v, h->pad_name);
            if (!mine || !strstr(l, "<input ") || attr(l, "name", v, sizeof v) || attr(l, "type", t, sizeof t) ||
                strcmp(t, "button"))
                continue;
            for (int b = 0; b < QB_N; b++)
                if (nm[b] && !strcmp(nm[b], v) && !attr(l, "id", t, sizeof t) && t[0] >= '0' && t[0] <= '9' &&
                    atoi(t) < n) {
                    h->code[b] = idx[atoi(t)];
                    got++;
                }
        }
        fclose(f);
        if (got > 5)
            return got;
    }
    return 0;
}

static int taken(const qp_hw *h, int c) {
    for (int b = 0; b < QB_N; b++)
        if (h->code[b] == c)
            return 1;
    return 0;
}

static void buttons(qp_hw *h, const uint8_t *k) {
    int idx[256], n = 0, rest = menu_buttons(h, k) == 0; /* RetroArch numbers buttons by order of their key codes */
    for (int c = BTN_MISC; c < KEY_MAX && n < 256; c++)
        if (BIT(k, c))
            idx[n++] = c;
    if (BIT(k, BTN_DPAD_UP) && BIT(k, BTN_DPAD_DOWN) && BIT(k, BTN_DPAD_LEFT) && BIT(k, BTN_DPAD_RIGHT)) {
        for (int b = 0; b < QB_N; b++)
            if (h->code[b] >= BTN_DPAD_UP && h->code[b] <= BTN_DPAD_RIGHT)
                h->code[b] = 0;
        for (int b = QB_UP; b <= QB_RIGHT; b++)
            h->code[b] = usual[b];
    } /* a d-pad has codes of its own: no counting, a pad without R3 would be off by one */
    if (BIT(k, BTN_DPAD_UP) || BIT(k, BTN_SOUTH))
        for (int b = 0; b < QB_N; b++)
            if (!h->code[b] && BIT(k, usual[b]) && !taken(h, usual[b]))
                h->code[b] = usual[b];
    for (int q = 0; q < 2 && rest; q++) {
        glob_t g;
        if (glob(RAPADS[q], 0, 0, &g))
            continue;
        int hit = 0;
        for (size_t i = 0; i < g.gl_pathc && !hit; i++) {
            FILE *f = fopen(g.gl_pathv[i], "re");
            char l[256], key[64], val[96];
            int mine = 0;
            int found[QB_N];
            memset(found, -1, sizeof found);
            if (!f)
                continue;
            while (fgets(l, sizeof l, f))
                if (sscanf(l, " %63[a-z0-9_] = \"%95[^\"]", key, val) == 2) {
                    if (!strcmp(key, "input_device"))
                        mine = same_name(val, h->pad_name);
                    for (int b = 0; b < QB_N; b++) {
                        char w[64];
                        CAT(w, "input_%s_btn", ra_name[b]);
                        if (!strcmp(w, key) && val[0] >= '0' && val[0] <= '9')
                            found[b] = atoi(val);
                    }
                }
            fclose(f);
            if (mine) {
                hit = 1;
                for (int b = 0; b < QB_N; b++)
                    if (!h->code[b] && found[b] >= 0 && found[b] < n && !taken(h, idx[found[b]]))
                        h->code[b] = idx[found[b]];
            }
        }
        globfree(&g);
        if (hit)
            break;
    }
    if (!h->code[QB_SELECT] && BIT(k, BTN_TRIGGER_HAPPY1) && !taken(h, BTN_TRIGGER_HAPPY1))
        h->code[QB_SELECT] = BTN_TRIGGER_HAPPY1;
    if (!h->code[QB_START] && BIT(k, BTN_TRIGGER_HAPPY2) && !taken(h, BTN_TRIGGER_HAPPY2))
        h->code[QB_START] = BTN_TRIGGER_HAPPY2;
}

static void sound(qp_hw *h) {
    char l[256], cur[48] = "";
    FILE *p = popen("amixer 2>/dev/null", "re");
    if (!p)
        return;
    int en = 0;
    char volfirst[48] = "";
    while (fgets(l, sizeof l, p)) {
        char n[48];
        if (sscanf(l, "Simple mixer control '%47[^']", n) == 1) {
            strcpy(cur, n);
            en = 0;
            continue;
        }
        if (strstr(l, "Capabilities:")) {
            if (strstr(l, "enum"))
                en = 1;
            if (strstr(l, "pvolume") || (strstr(l, " volume") && !strstr(l, "cvolume"))) {
                if (!strcmp(cur, "Playback") || !strcmp(cur, "Master"))
                    strcpy(h->amix_vol, cur);
                if (!volfirst[0])
                    strcpy(volfirst, cur);
            }
        }
        if (en && strstr(l, "Items:") && strstr(l, "'SPK'")) {
            strcpy(h->amix_path, cur);
            h->n_paths = 0;
            for (char *s = strchr(l, '\''); s && h->n_paths < 8;) {
                char *e = strchr(s + 1, '\'');
                if (!e)
                    break;
                *e = 0;
                if (!strcmp(s + 1, "OFF") || !strcmp(s + 1, "SPK") || !strcmp(s + 1, "HP") || !strcmp(s + 1, "SPK_HP"))
                    snprintf(h->paths[h->n_paths++], 24, "%s", s + 1);
                s = strchr(e + 1, '\'');
            }
        }
    }
    pclose(p);
    if (!h->amix_vol[0])
        strcpy(h->amix_vol, volfirst);
    /* RK3566 consoles turn the sound down in software ("Master"), the others in the chip ("Playback"); the player's
     * sound file says which */
    FILE *f = fopen("/home/ark/.asoundrc", "re");
    int soft = 0;
    if (f) {
        while (fgets(l, sizeof l, f))
            soft |= strstr(l, "softvol") != 0;
        fclose(f);
        char t[80];
        CAT(t, "amixer sget %s >/dev/null 2>&1", soft ? "Master" : "Playback");
        if (!system(t))
            strcpy(h->amix_vol, soft ? "Master" : "Playback");
    }
}

void qp_detect(qp_hw *h) {
    char p[300], b[1024];
    memset(h, 0, sizeof *h);
    glob_t g;
    long best = 0;
    if (!glob("/sys/class/backlight/*", 0, 0, &g)) {
        for (size_t i = 0; i < g.gl_pathc; i++) {
            CAT(p, "%s/max_brightness", g.gl_pathv[i]);
            long m = rdl(p, 0);
            if (m > best) {
                best = m;
                CAT(h->backlight, "%s", g.gl_pathv[i]);
                h->bl_max = m;
            }
        }
        globfree(&g);
    }
    int top = 0;
    uint8_t k[96];
    if (!glob("/dev/input/event*", 0, 0, &g)) {
        for (size_t i = 0; i < g.gl_pathc; i++) {
            int f = open(g.gl_pathv[i], O_RDONLY | O_CLOEXEC);
            if (f < 0)
                continue;
            uint8_t t[96];
            int s = pad_score(f, t);
            if (s > top) {
                top = s;
                memcpy(k, t, 96);
                CAT(h->pad, "%s", g.gl_pathv[i]);
                ioctl(f, EVIOCGNAME(sizeof h->pad_name), h->pad_name);
            }
            close(f);
        }
        globfree(&g);
    }
    if (top)
        buttons(h, k);
    if (!glob("/sys/class/power_supply/*", 0, 0, &g)) {
        for (size_t i = 0; i < g.gl_pathc; i++) {
            CAT(p, "%s/type", g.gl_pathv[i]);
            rd(p, b, sizeof b);
            CAT(p, "%s/capacity", g.gl_pathv[i]);
            if (!strcmp(b, "Battery") && rdl(p, -1) >= 0)
                CAT(h->battery, "%s", g.gl_pathv[i]);
        }
        globfree(&g);
    }
    if (!glob("/sys/devices/system/cpu/cpufreq/policy*", 0, 0, &g)) {
        for (size_t i = 0; i < g.gl_pathc && h->n_cpu < 4; i++)
            freqs(&h->cpu[h->n_cpu++], g.gl_pathv[i], 1);
        globfree(&g);
    }
    if (!glob("/sys/class/devfreq/*", 0, 0, &g)) {
        for (size_t i = 0; i < g.gl_pathc; i++) {
            const char *n = strrchr(g.gl_pathv[i], '/') + 1;
            if (strstr(n, "gpu") || strstr(n, "mali"))
                freqs(&h->gpu, g.gl_pathv[i], 0);
            else if (strstr(n, "dmc") || strstr(n, "ddr"))
                freqs(&h->mem, g.gl_pathv[i], 0);
        }
        globfree(&g);
    }
    h->cores = sysconf(_SC_NPROCESSORS_CONF);
    if (!glob("/sys/class/net/*/wireless", 0, 0, &g)) {
        char *s = g.gl_pathv[0] + 15;
        char *e = strchr(s, '/');
        CAT(h->iface, "%.*s", (int)(e - s), s);
        globfree(&g);
    }
    if (!h->iface[0] && !glob("/sys/class/net/wlan*", 0, 0, &g)) {
        CAT(h->iface, "%s", g.gl_pathv[0] + 15);
        globfree(&g);
    }
    rd("/proc/device-tree/model", h->dtname, sizeof h->dtname);
    rd("/home/ark/.config/.DEVICE", h->device, sizeof h->device);
    rd("/proc/cmdline", b, sizeof b);
    char *r = strstr(b, "fbcon=rotate:");
    if (r)
        h->rotate = atoi(r + 13) & 3;
    sound(h);
}
