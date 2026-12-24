/* Part of page.c: save states with pictures, one volume for each thing the sound goes to, what games take from the
 * battery, and Homelab Home. */
#include "conf.h"
#include "lock.h"
#include "ui.h"
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-function"
#pragma GCC diagnostic ignored "-Wsign-compare"
#define STB_IMAGE_IMPLEMENTATION
#define STB_IMAGE_STATIC
#define STBI_ONLY_PNG
#define STBI_NO_LINEAR
#define STBI_NO_HDR
#include "stb_image.h"
#pragma GCC diagnostic pop

/* --- save states --------------------------------------------------------------------------------------------------- */
#define PICS "/dev/shm/quickpanel.pics"
#define SHOWN_SAVES 12

typedef struct {
    int slot; /* -1 = the one RetroArch makes when a game is closed */
    time_t t;
    char file[700];
} state;

static int by_time(const void *a, const void *b) {
    time_t x = ((const state *)a)->t, y = ((const state *)b)->t;
    return x < y ? 1 : x > y ? -1 : 0;
}

/* "DIR/GAME.state": next to the game unless RetroArch was told something else; it may also sort them into a folder for
 * each emulator */
static int state_base(char *o, size_t n) {
    char core[96] = "", rom[1024] = "", b[32], cfgf[200], dir[600] = "", own[256], v[16], nice[96];
    int pid;
    if (!ra_game(&pid, core, sizeof core, rom, sizeof rom) || *rom != '/')
        return -1;
    CAT(cfgf, "/proc/%d/comm", pid);
    rd(cfgf, b, sizeof b);
    CAT(cfgf, "%s", !strcmp(b, "retroarch32") ? HOME "/.config/retroarch32/retroarch.cfg" : RA "/retroarch.cfg");
    char *file = strrchr(rom, '/');
    *file++ = 0;
    char *dot = strrchr(file, '.');
    if (dot && dot > file)
        *dot = 0;
    ra_cfg(cfgf, "savestates_in_content_dir", v, sizeof v);
    if (strcmp(v, "true") && !ra_cfg(cfgf, "savestate_directory", own, sizeof own) && *own && strcmp(own, "default"))
        CAT(dir, "%s%s", *own == '~' ? HOME : "", own + (*own == '~'));
    else
        CAT(dir, "%s", rom);
    ra_cfg(cfgf, "sort_savestates_by_content_enable", v, sizeof v);
    if (!strcmp(v, "true")) {
        char *up = strrchr(rom, '/');
        size_t k = strlen(dir);
        snprintf(dir + k, sizeof dir - k, "/%s", up ? up + 1 : rom);
    }
    ra_cfg(cfgf, "sort_savestates_enable", v, sizeof v);
    if (!strcmp(v, "true")) {
        if (core_name(core, nice, sizeof nice))
            return -1;
        size_t k = strlen(dir);
        snprintf(dir + k, sizeof dir - k, "/%s", nice);
    }
    snprintf(o, n, "%s/%s.state", dir, file);
    return 0;
}

static int states(const char *base, state *o, int max) {
    char p[720];
    int n = 0;
    struct stat s;
    for (int i = -1; i < 100 && n < max; i++) {
        if (i < 0)
            CAT(p, "%s.auto", base);
        else if (!i)
            CAT(p, "%s", base);
        else
            CAT(p, "%s%d", base, i);
        if (stat(p, &s) || !s.st_size)
            continue;
        o[n].slot = i;
        o[n].t = s.st_mtime;
        CAT(o[n].file, "%s", p);
        n++;
    }
    qsort(o, n, sizeof *o, by_time);
    return n;
}

/* a small copy of the state's picture, so that the panel itself has no work with it: UI_PIC_W x UI_PIC_H, 4 bytes each */
static int small_pic(const char *png, int k, char *o, size_t n) {
    int w, h, c;
    struct stat s;
    if (stat(png, &s) || s.st_size > 8 << 20)
        return -1;
    snprintf(o, n, PICS "/%d-%lx", k, (long)s.st_mtime ^ (long)s.st_size << 20);
    if (!access(o, R_OK))
        return 0;
    if (!stbi_info(png, &w, &h, &c) || w < 16 || h < 16 || w > 4096 || h > 4096)
        return -1;
    char old[80];
    glob_t g;
    CAT(old, PICS "/%d-*", k); /* what was at this line before */
    if (!glob(old, 0, 0, &g)) {
        for (size_t i = 0; i < g.gl_pathc; i++)
            unlink(g.gl_pathv[i]);
        globfree(&g);
    }
    uint8_t *p = stbi_load(png, &w, &h, &c, 3);
    if (!p)
        return -1;
    static uint32_t to[UI_PIC_W * UI_PIC_H];
    /* the whole picture, cut at the sides or top to 4:3 */
    float cw = w, ch = h, want = (float)UI_PIC_W / UI_PIC_H;
    if (cw / ch > want)
        cw = ch * want;
    else
        ch = cw / want;
    float sx = (w - cw) / 2, sy = (h - ch) / 2;
    for (int y = 0; y < UI_PIC_H; y++)
        for (int x = 0; x < UI_PIC_W; x++) {
            int x0 = sx + x * cw / UI_PIC_W, x1 = sx + (x + 1) * cw / UI_PIC_W, y0 = sy + y * ch / UI_PIC_H,
                y1 = sy + (y + 1) * ch / UI_PIC_H, m = 0, r = 0, g = 0, b = 0;
            x1 += x1 == x0;
            y1 += y1 == y0;
            for (int j = y0; j < y1 && j < h; j++)
                for (int i = x0; i < x1 && i < w; i++, m++) {
                    const uint8_t *q = p + (j * w + i) * 3;
                    r += q[0], g += q[1], b += q[2];
                }
            m += !m;
            to[y * UI_PIC_W + x] = (uint32_t)(r / m) << 16 | (uint32_t)(g / m) << 8 | (uint32_t)(b / m);
        }
    stbi_image_free(p);
    char t[160];
    CAT(t, "%s.new", o);
    int f = open(t, O_CREAT | O_TRUNC | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0644);
    if (f < 0)
        return -1;
    int bad = write(f, to, sizeof to) != (ssize_t)sizeof to;
    close(f);
    return bad || rename(t, o);
}

static void p_saves(void) {
    char base[700], when[48], pic[128], png[720];
    puts("TITLE\tSave states");
    if (state_base(base, sizeof base)) {
        puts("I\tNo RetroArch game is running");
        return;
    }
    static state s[101];
    int n = states(base, s, 101), over = cfg("slotdo", 0);
    if (mkdir(PICS, 0755)) {
    }
    puts("A\tnew\tSave in a new place");
    if (!n) {
        puts("I\tNo saves of this game yet");
        return;
    }
    printf("C\tdo\tA button\t%d\tLoads,Saves over it\n", over == 1);
    int left_pictures = 0;
    for (int i = 0; i < n && i < SHOWN_SAVES; i++) {
        *pic = 0;
        CAT(png, "%s.png", s[i].file);
        if (small_pic(png, i, pic, sizeof pic)) {
            *pic = 0;
            left_pictures++;
        }
        ago(s[i].t, when, sizeof when);
        *when -= *when >= 'a' && *when <= 'z' ? 32 : 0;
        if (s[i].slot < 0)
            printf("V\tgo:-1\t%s\t\tWhen the game was closed\t%s\n", when, pic);
        else
            printf("V\tgo:%d\t%s\t\tSlot %d\t%s\n", s[i].slot, when, s[i].slot, pic);
    }
    if (n > SHOWN_SAVES)
        printf("I\t%d older ones\t\tNext and previous save slot still reach them\n", n - SHOWN_SAVES);
    if (left_pictures == n)
        puts("I\tPictures\t\tCome with the next saves, once RetroArch was started again");
}

static int set_saves(const char *id, const char *v) {
    if (!strcmp(id, "do")) {
        conf_put(CONF, "slotdo", v);
        puts("Z\tconf");
        return 0;
    }
    char base[700];
    if (state_base(base, sizeof base))
        return fail("no RetroArch game is running");
    if (!strcmp(id, "new")) {
        static state s[101];
        int n = states(base, s, 101), k = 0;
        for (int i = 0; i < n; i++)
            if (s[i].slot == k)
                k++, i = -1;
        printf("D\tsave:%d\n", k);
        return 0;
    }
    int k;
    if (sscanf(id, "go:%d", &k) != 1)
        return 1;
    if (cfg("slotdo", 0) == 1) {
        if (k < 0)
            return fail("RetroArch writes this one itself");
        printf("D\tsave:%d\n", k);
    } else
        printf("D\tload:%d\n", k);
    return 0;
}

/* RetroArch only knows "next" and "previous", not which slot it is at. So its own button is pressed, and the library
 * inside the game (lock.c) hands it the file of the wanted slot this once. */
static int slot_do(qp_hw *h, const char *c) {
    char base[700], to[740], old[60];
    int k = atoi(c + 5), load = *c == 'l';
    if (state_base(base, sizeof base) || k < -1 || k > 999)
        return 1;
    if (k < 0)
        CAT(to, "%s.auto", base);
    else if (!k)
        CAT(to, "%s", base);
    else
        CAT(to, "%s%d", base, k);
    CAT(old, "%s.new", SLOT_FILE);
    int f = open(old, O_CREAT | O_TRUNC | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0644);
    if (f < 0 || write(f, to, strlen(to)) != (ssize_t)strlen(to))
        return 1;
    close(f);
    if (rename(old, SLOT_FILE))
        return 1;
    int r = game(h, load ? "load" : "save");
    usleep(load ? 1500000 : 3000000); /* the picture of a new state is written a moment later */
    unlink(SLOT_FILE);
    return r;
}

/* pictures beside the states: switched on once, while no game runs (RetroArch writes its settings when it ends). Whoever
 * turns it off again in RetroArch keeps it off. */
void state_pictures(void) {
    static const char *const F[] = {RA "/retroarch.cfg", HOME "/.config/retroarch32/retroarch.cfg"};
    char v[16];
    if (!conf_get(CONF, "statepics", v, sizeof v))
        return;
    for (int i = 0; i < 2; i++) {
        if (ra_cfg(F[i], "savestate_thumbnail_enable", v, sizeof v) || strcmp(v, "false"))
            continue;
        if (run(5, 0, 0, "sed", "-i", "s/^savestate_thumbnail_enable = \"false\"/savestate_thumbnail_enable = \"true\"/",
                F[i], NULL) ||
            owner(F[i])) {
        }
    }
    conf_put(CONF, "statepics", "1");
}

/* --- one volume for each output ------------------------------------------------------------------------------------ */
#define VOLUMES DIRC "/volumes"
#define LAST "/dev/shm/quickpanel.sound" /* where the sound went when it was looked at last, and how loud it was */

/* "SPK", "HP" … or the earbuds' address */
static int sound_now(qp_hw *h, char *key, size_t n, int *vol) {
    char s[160];
    int bt = bt_sink(s, sizeof s);
    if (bt) {
        char *m = strstr(s, bt == 2 ? "dev_" : "bluez_");
        snprintf(key, n, "bt %.70s", m ? m : s);
        for (char *q = key; *q; q++)
            if (*q == '/' || *q == '=')
                *q = '_';
    } else {
        char now[24] = "";
        if (h->amix_path[0]) {
            run(3, big, sizeof big, "amixer", "sget", h->amix_path, NULL);
            char *q = strstr(big, "Item0: '");
            if (q)
                sscanf(q + 8, "%23[^']", now);
        }
        snprintf(key, n, "%s", *now ? now : "console");
    }
    *vol = silent(volume1, h, 0, "\"percent\":");
    return *vol >= 0 ? 0 : -1;
}

static void sound_keep(const char *key, int vol) {
    char v[96], was[16];
    CAT(v, "%d", vol);
    if (conf_get(VOLUMES, key, was, sizeof was) || atoi(was) != vol)
        conf_put(VOLUMES, key, v);
    FILE *f = fopen(LAST, "we");
    if (f) {
        fprintf(f, "%d %s\n", vol, key);
        fclose(f);
    }
}

/* "note": remember how loud it is now.  "follow": the sound may go somewhere else than before: use that one's volume */
int sound_step(qp_hw *h, int follow) {
    char now[96], last[96] = "", b[128], v[16];
    int vol, was = -1;
    if (sound_now(h, now, sizeof now, &vol))
        return 1;
    if (rd(LAST, b, sizeof b) > 0)
        sscanf(b, "%d %95[^\n]", &was, last);
    if (follow && *last && strcmp(last, now)) {
        int on = 1;
        if (!conf_get(CONF, "volmem", v, sizeof v))
            on = atoi(v);
        /* the console's own outputs share one control, so it still stands where the old one had it */
        if (strncmp(last, "bt ", 3) && strncmp(now, "bt ", 3))
            was = vol;
        if (was >= 0)
            sound_keep(last, was);
        if (on && !conf_get(VOLUMES, now, v, sizeof v) && atoi(v) != vol) {
            vol = atoi(v);
            silent(volume1, h, v, "\"percent\":");
        }
    }
    sound_keep(now, vol);
    return 0;
}

/* changes when earbuds come or go or something is plugged in; asks no other program */
unsigned sound_sign(void) {
    static int jack = -2;
    unsigned r = 5381;
    glob_t g;
    if (!glob("/sys/class/bluetooth/hci*:*", 0, 0, &g)) {
        for (size_t i = 0; i < g.gl_pathc; i++)
            for (const char *p = g.gl_pathv[i]; *p; p++)
                r = r * 33 + (unsigned char)*p;
        globfree(&g);
    }
    if (jack == -2) {
        jack = -1;
        if (!glob("/dev/input/event*", 0, 0, &g)) {
            for (size_t i = 0; i < g.gl_pathc && jack < 0; i++) {
                unsigned long can[1] = {0};
                int f = open(g.gl_pathv[i], O_RDONLY | O_NONBLOCK | O_CLOEXEC);
                if (f >= 0 && ioctl(f, EVIOCGBIT(EV_SW, sizeof can), can) > 0 && can[0] >> SW_HEADPHONE_INSERT & 1)
                    jack = f;
                else if (f >= 0)
                    close(f);
            }
            globfree(&g);
        }
    }
    unsigned long sw[1] = {0};
    if (jack >= 0 && ioctl(jack, EVIOCGSW(sizeof sw), sw) >= 0)
        r = r * 33 + (sw[0] >> SW_HEADPHONE_INSERT & 1);
    return r;
}

/* --- what games take from the battery ------------------------------------------------------------------------------ */
#define USED DIRC "/battery" /* name, seconds, thousandths of a watt hour, last time */
#define MOST 60

typedef struct {
    char name[128];
    long sec, mwh, last;
} use;

static int used_read(use *u, int max) {
    FILE *f = fopen(USED, "re");
    char l[256];
    int n = 0;
    while (f && n < max && fgets(l, sizeof l, f))
        if (sscanf(l, "%127[^\t]\t%ld\t%ld\t%ld", u[n].name, &u[n].sec, &u[n].mwh, &u[n].last) == 4 && u[n].sec > 0)
            n++;
    if (f)
        fclose(f);
    return n;
}

void used_add(const char *name, long sec, long mwh) {
    static use u[MOST + 1];
    int n = used_read(u, MOST), k = 0;
    while (k < n && strcmp(u[k].name, name))
        k++;
    if (k == n) {
        if (n == MOST) { /* the one not played for the longest time makes room */
            k = 0;
            for (int i = 1; i < n; i++)
                if (u[i].last < u[k].last)
                    k = i;
        } else
            n++;
        memset(&u[k], 0, sizeof u[k]);
        CAT(u[k].name, "%s", name);
    }
    if (u[k].sec > 40 * 3600) { /* old hours count less, so that a new setting shows */
        u[k].sec /= 2;
        u[k].mwh /= 2;
    }
    u[k].sec += sec;
    u[k].mwh += mwh;
    u[k].last = time(0);
    mkconf();
    FILE *f = fopen(USED ".new", "we");
    if (!f)
        return;
    for (int i = 0; i < n; i++)
        fprintf(f, "%s\t%ld\t%ld\t%ld\n", u[i].name, u[i].sec, u[i].mwh, u[i].last);
    int bad = fclose(f);
    if (owner(USED ".new") || bad || rename(USED ".new", USED)) {
    }
}

static int by_use(const void *a, const void *b) {
    const use *x = a, *y = b;
    double p = (double)x->mwh / x->sec, q = (double)y->mwh / y->sec;
    return p < q ? 1 : p > q ? -1 : 0;
}

static void p_battery(qp_hw *h) {
    static use u[MOST];
    char p[220], a[32], b[32];
    int n = used_read(u, MOST), shown_ = 0;
    puts("TITLE\tBattery use");
    CAT(p, "%s/charge_full", h->battery);
    double full = rdl(p, 0) / 1e6 * 3.7; /* watt hours */
    printf("W\tlowbat\tWarn when it runs low\t%d\tAt 20, 10 and 5%%, over any game\n", cfg("lowbat", 1));
    qsort(u, n, sizeof *u, by_use);
    for (int i = 0; i < n; i++) {
        if (u[i].sec < 180)
            continue;
        if (!shown_++)
            puts("H\tMost hungry first");
        double w = u[i].mwh / 1000.0 / (u[i].sec / 3600.0);
        *a = 0;
        if (full > .5 && w > .05)
            hm((long)(full / w * 60), a, sizeof a);
        hm(u[i].sec / 60, b, sizeof b);
        printf("I\t%s\t%.1f W\t%s%s%sPlayed %s\n", clean(u[i].name), w, *a ? "A full charge lasts " : "", a,
               *a ? ". " : "", b);
    }
    if (!shown_)
        puts("I\tNothing yet\t\tFills up while you play on battery");
    else
        puts("H\tList\nA\tforget\tEmpty the list");
}

static int set_battery(const char *id, const char *v) {
    if (!strcmp(id, "lowbat")) {
        conf_put(CONF, "lowbat", v);
        puts("Z\tconf");
        return 0;
    }
    if (strcmp(id, "forget"))
        return 1;
    unlink(USED);
    puts("M\tEmptied\nR");
    return 0;
}

/* --- Homelab Home, the menu in place of the console's own ---------------------------------------------------------- */
#define HOMEAPP QPDIR "/home.sh"

static int home_there(void) {
    return !access("/etc/systemd/system/emulationstation.service.d/homelab-home.conf", F_OK) &&
           !access(HOME "/homelab-home/emulationstation", X_OK);
}

static void home_row(void) {
    if (access(HOMEAPP, R_OK))
        return;
    if (home_there())
        puts("H\tHomelab Home\nA\thome:remove\tBack to the console's own menu\t\tThe menu restarts once");
    else
        puts("H\tHomelab Home\nA\thome:install\tInstall Homelab Home\t\tA new menu for your games. The console's own one "
             "stays and comes back from here");
}

static int home_set(const char *what) {
    char nm[128];
    int pid, ra;
    if (now_playing(nm, sizeof nm, &pid, &ra))
        return fail("close the game first");
    puts("B\tOne moment…");
    fflush(stdout);
    *big = 0;
    if (run(240, big, sizeof big, "sh", HOMEAPP, what, NULL)) {
        char *l = big + strlen(big);
        while (l > big && (l[-1] == '\n' || !*l))
            *--l = 0;
        while (l > big && l[-1] != '\n')
            l--;
        printf("M\t%s\n", *l ? l : "It did not work");
        return 0;
    }
    puts(!strcmp(what, "remove") ? "M\tThe console's own menu is back\nR" : "M\tInstalled\nR");
    return 0;
}

/* --- new versions of the panel and of Homelab Home ------------------------------------------------------------------- */
#define LOOKED "/var/tmp/quickpanel-github/asked."

/* VERSION is the moment it was made, 202612240228: shown as 24.12.2026 */
static void made(const char *dir, char *o, size_t n) {
    char f[200], v[32];
    CAT(f, "%s/VERSION", dir);
    if (rd(f, v, sizeof v) < 0 || strspn(v, "0123456789") < 8)
        snprintf(o, n, "%s", "-");
    else
        snprintf(o, n, "%.2s.%.2s.%.4s", v + 6, v + 4, v);
}

static void looked(const char *what, char *o, size_t n) {
    char f[100];
    struct stat s;
    CAT(f, LOOKED "%s", what);
    if (stat(f, &s)) {
        snprintf(o, n, "%s", "");
        return;
    }
    long m = (time(0) - s.st_mtime) / 60;
    if (m < 60)
        snprintf(o, n, "Looked %ld min ago", m < 0 ? 0 : m);
    else if (m < 48 * 60)
        snprintf(o, n, "Looked %ld h ago", m / 60);
    else
        snprintf(o, n, "Looked %ld days ago", m / 1440);
}

static void p_update(void) {
    char v[24], w[60];
    made(QPDIR, v, sizeof v);
    looked("panel", w, sizeof w);
    printf("TITLE\tUpdates\nI\tQuick panel\t%s\t%s\n", v, w);
    if (home_there()) {
        made(HOME "/homelab-home", v, sizeof v);
        looked("home", w, sizeof w);
        printf("I\tHomelab Home\t%s\t%s\n", v, w);
    }
    printf("A\tlook\tLook for updates\nW\tautoupdate\tInstall by itself\t%d\tLooks on GitHub once a day\n", cfg("autoupdate", 1));
}

static int set_update(const char *id, const char *v) {
    if (!strcmp(id, "autoupdate")) {
        if (conf_put(CONF, id, v))
            return fail("could not save this");
        return 0;
    }
    if (strcmp(id, "look"))
        return 1;
    puts("B\tLooking…");
    fflush(stdout);
    *big = 0;
    run(60, big, sizeof big, "python3", QPDIR "/github.py", "check", NULL);
    if (strstr(big, "\tnew\t")) {
        int f = open("/dev/shm/quickpanel.look", O_CREAT | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0644);
        if (f >= 0)
            close(f);
        run(10, 0, 0, "systemctl", "start", "--no-block", "quickpanel-update.service", NULL);
        puts(strstr(big, "home\tnew") ? "M\tNew version: installs now, the menu has it after a restart" : "M\tNew version: installs now");
        return 0;
    }
    char *e = strstr(big, "\terror\t");
    if (e) {
        e += 7;
        e[strcspn(e, "\n")] = 0;
        printf("M\t%s\n", e);
    } else
        puts(strstr(big, "same") ? "M\tYou have the newest version" : "M\tNo project is set for updates");
    puts("R");
    return 0;
}
