/* qp daemon                the service: waits for the buttons, shows the panel, the numbers over a game, and does auto
 * power qp ACTION ...            one action, one JSON line (the Homelab Retro app can use it too) qp page ID | set ID
 * LINE VALUE    what the panel itself asks, see page.c qp fps [ms]              frame rate of whatever is on the screen
 * qp shot FILE SECONDS PAGE   test: opens the panel for some seconds and writes its picture (ppm) */
#include "conf.h"
#include "ui.h"
#include "clip.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <grp.h>
#include <math.h>
#include <poll.h>
#include <pthread.h>
#include <pwd.h>
#include <signal.h>
#include <time.h>
#include <unistd.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <linux/input.h>
#define CAT(o, ...) snprintf(o, sizeof o, __VA_ARGS__)
#ifndef IDLE_S
#define IDLE_S 300
#endif
#define FROZEN "/dev/shm/quickpanel.frozen"
static qp_hw H;
static qp_screen S;
static qp_pad P;
static qp_surf big[2], small_[2];
static int bi, si, LW, LH, up_, hud_up;
static uint32_t *pan, *hudpx;
#define OPENED "/dev/shm/quickpanel.open"
static volatile sig_atomic_t bye, asked;
static int dark, was_bright, paused_pid;
static char after[200];
static int64_t after_at;

static struct {
    int hud, autop, lock, fps, tear, tdp, tdpw, night, pause, hold, colour, remind, text, turn, swap, lowbat, clip;
    qp_want want;
    char combo[64];
} K;

static time_t conf_seen; /* the settings may be changed by the Homelab Retro app too */

/* --- questions to page.c or a plugin, each its own small program so nothing here ever waits --- */
typedef struct {
    pid_t pid;
    int fd, set;
    char page[96], id[96], buf[16384];
    size_t n;
    int64_t t;
} job;

static job J[8];

static struct {
    int on;
    char page[96], id[96], val[16];
} late;

static void as_player(void) {
    struct passwd *u = getpwnam("ark");
    if (!u)
        return;
    initgroups("ark", u->pw_gid);
    if (setgid(u->pw_gid) || setuid(u->pw_uid))
        _exit(126);
    char r[64];
    CAT(r, "/run/user/%d", (int)u->pw_uid);
    setenv("HOME", u->pw_dir, 1);
    setenv("USER", "ark", 1);
    setenv("XDG_RUNTIME_DIR", r, 1);
}

/* what a line says while it is being done; the program doing it may say more, see jobs() */
static const char *doing(const char *id) {
    static const char *const W[][2] = {
        {"up:", "Connecting…"},      {"new:", "Connecting…"},    {"on:", "Connecting…"}, {"reconnect", "Connecting…"},
        {"drop:", "Disconnecting…"}, {"off:", "Disconnecting…"}, {"scan", "Searching…"}, {"pair:", "Pairing…"}};
    for (unsigned i = 0; i < sizeof W / sizeof *W; i++)
        if (!strncmp(id, W[i][0], strlen(W[i][0])))
            return W[i][1];
    return "One moment…";
}

static void start(const char *page, const char *id, const char *val) {
    job *j = 0;
    for (int i = 0; i < 8; i++) {
        if (!J[i].pid) {
            if (!j)
                j = &J[i];
            continue;
        }
        if (!strcmp(J[i].page, page) && J[i].set == (id != 0) && (!id || !strcmp(J[i].id, id))) {
            if (id) {
                late.on = 1;
                CAT(late.page, "%s", page);
                CAT(late.id, "%s", id);
                CAT(late.val, "%s", val);
            }
            return;
        }
    }
    if (!j) {
        if (id)
            ui_say("Still busy, try again");
        return;
    }
    int p[2];
    if (pipe2(p, O_CLOEXEC))
        return;
    pid_t k = fork();
    if (!k) {
        setpgid(0, 0);
        dup2(p[1], 1);
        int z = open("/dev/null", O_RDWR);
        dup2(z, 0);
        dup2(z, 2);
        signal(SIGTERM, SIG_DFL);
        signal(SIGINT, SIG_DFL);
        const char *verb = id ? "set" : "page";
        if (!strncmp(page, "p:", 2) || !strncmp(page, "homelab", 7)) {
            char nm[64], run[200];
            const char *sub = "";
            if (*page == 'h') {
                strcpy(nm, "_homelab");
                const char *s = strchr(page, '/');
                if (s)
                    sub = s + 1;
            } else {
                CAT(nm, "%s", page + 2);
                char *s = strchr(nm, '/');
                if (s) {
                    *s = 0;
                    sub = strchr(page, '/') + 1;
                }
            }
            if (strchr(nm, '/') || strstr(nm, ".."))
                _exit(1);
            CAT(run, PLUGINS "/%s/run", nm);
            as_player();
            char d[200];
            CAT(d, PLUGINS "/%s", nm);
            if (chdir(d))
                _exit(1);
            setenv("QP", QPDIR "/qp", 1);
            setenv("QP_PAGE", sub, 1);
            if (id)
                setenv("QP_VALUE", val, 1);
            execl(run, run, verb, sub, id ? id : "", id ? val : "", (char *)0);
            _exit(127);
        }
        const char *self = QPDIR "/qp";
        char exe[200];
        ssize_t n = readlink("/proc/self/exe", exe, 199);
        if (n > 0) {
            exe[n] = 0;
            self = exe;
        }
        if (id && strlen(val) > 3) {
            setenv("QP_VALUE", val, 1);
            val = "";
        }
        execl(self, self, verb, page, id ? id : (char *)0, val, (char *)0);
        _exit(127);
    }
    close(p[1]);
    if (k < 0) {
        close(p[0]);
        return;
    }
    fcntl(p[0], F_SETFL, O_NONBLOCK);
    j->pid = k;
    j->fd = p[0];
    j->set = id != 0;
    CAT(j->page, "%s", page);
    CAT(j->id, "%s", id ? id : "");
    j->n = 0;
    if (id)
        ui_busy(page, id, doing(id));
    j->t = now_us();
}

static int home;
static int64_t looked; /* home: 0 no Homelab, 1 one seen on this Wi-Fi, 2 connected to one */

static void c_ask(const char *p) {
    start(p, 0, 0);
}

static void c_set(const char *p, const char *i, const char *v) {
    start(p, i, v);
}

static const struct {
    const char *key;
    int none, *to;
} SET[] = {{"hud", 0, &K.hud},
           {"auto", 0, &K.autop},
           {"lock", -1, &K.lock},
           {"fps", 60, &K.fps},
           {"cpu", 3, &K.want.cpu},
           {"cpuman", 0, &K.want.cpuman},
           {"cpuclk", 0, &K.want.cpuclk},
           {"gpuman", 0, &K.want.gpuman},
           {"gpu", 5, &K.want.gpu},
           {"over", 0, &K.want.over},
           {"tear", 0, &K.tear},
           {"tdp", 0, &K.tdp},
           {"tdpw", 3, &K.tdpw},
           {"night", 0, &K.night},
           {"pause", 0, &K.pause},
           {"hold", 0, &K.hold},
           {"accent", 0, &K.colour},
           {"remind", 0, &K.remind},
           {"lowbat", 1, &K.lowbat},
           {"clip", 0, &K.clip},
           {"text", 0, &K.text},
           {"turn", 0, &K.turn},
           {"swap", 0, &K.swap}};

static time_t conf_time(void) {
    struct stat st;
    return stat(CONF, &st) ? 0 : st.st_mtime;
}

/* the highlight colour had another name and no "from the theme" before 2026-12-24 */
static void old_conf(void) {
    char b[8], n[8];
    old_rate(CONF);
    if (conf_get(CONF, "colour", b, sizeof b))
        return;
    CAT(n, "%d", atoi(b) + 1);
    if (atoi(b) > 0 && conf_get(CONF, "accent", b, sizeof b))
        conf_put(CONF, "accent", n);
    conf_put(CONF, "colour", 0);
}

static void load_conf(void) {
    char nm[128] = "", gf[400] = "", b[32];
    int pid, ra;
    if (now_playing(nm, sizeof nm, &pid, &ra))
        game_conf(nm, gf, sizeof gf);
    if (*gf)
        old_rate(gf);
    for (unsigned i = 0; i < sizeof SET / sizeof *SET; i++) {
        *SET[i].to = SET[i].none;
        if ((*gf && !conf_get(gf, SET[i].key, b, sizeof b)) || !conf_get(CONF, SET[i].key, b, sizeof b))
            *SET[i].to = atoi(b);
    }
    if (K.lock < 0)
        K.lock = K.autop; /* auto power needs something to hold, unless the limit was switched off */
    K.fps = K.fps < FPS_MIN || K.fps > 60 ? 60 : K.fps;
    if (conf_get(CONF, "combo", K.combo, sizeof K.combo) || pad_combo(&P, &H, K.combo)) {
        strcpy(K.combo, COMBO);
        pad_combo(&P, &H, K.combo);
    }
    conf_get(CONF, "theme", b, sizeof b);
    ui_look(b, K.colour, K.text);
    P.hold_ms = K.hold > 0 ? 200 * (K.hold > 3 ? 3 : K.hold) : 50;
    if (P.n < 2 && P.hold_ms < 400)
        P.hold_ms = 400;
    conf_seen = conf_time();
} /* a normal press of both lasts about 130 ms */

/* --- frame rate, measured beside everything else, only while someone wants it --- */
static volatile float fps_now = -1;
static volatile int fps_want;
static volatile int fps_n;
static volatile int fps_busy;

static void *fps_main(void *x) {
    (void)x;
    for (;;) {
        fps_busy = 1;
        __sync_synchronize();
        if (!fps_want || scr_halt) {
            fps_busy = 0;
            fps_now = -1;
            usleep(300000);
            continue;
        }
        float f = 0, w = 0;
        int r = scr_fps(&S, 0, 1000, &f, &w);
        fps_busy = 0;
        fps_now = r ? -1 : f;
        fps_n++;
        if (r)
            usleep(100000);
    }
    return 0;
}

/* --- numbers for the overlay --- */
static long bat_ma, bat_mv;
static float ema;

static long temp_of(const char *want) {
    glob_t g;
    long r = 0;
    if (glob("/sys/class/thermal/thermal_zone*/type", 0, 0, &g))
        return 0;
    for (size_t i = 0; i < g.gl_pathc; i++) {
        char b[48], p[120];
        rd(g.gl_pathv[i], b, sizeof b);
        if (strcasestr(b, want) || (!r && !strcmp(want, "cpu") && (strstr(b, "soc") || strstr(b, "package")))) {
            CAT(p, "%.*s/temp", (int)(strrchr(g.gl_pathv[i], '/') - g.gl_pathv[i]), g.gl_pathv[i]);
            long t = rdl(p, 0);
            if (t > 1000)
                t /= 1000;
            if (t > r)
                r = t;
        }
    }
    globfree(&g);
    return r;
}

static int cpu_use(void) {
    static long lb, lt;
    char b[256];
    FILE *f = fopen("/proc/stat", "re");
    if (!f || !fgets(b, sizeof b, f)) {
        if (f)
            fclose(f);
        return 0;
    }
    fclose(f);
    long v[8] = {0};
    sscanf(b, "cpu %ld %ld %ld %ld %ld %ld %ld %ld", v, v + 1, v + 2, v + 3, v + 4, v + 5, v + 6, v + 7);
    long t = 0;
    for (int i = 0; i < 8; i++)
        t += v[i];
    long idle = v[3] + v[4], busy = t - idle;
    int r = t > lt ? 100 * (busy - lb) / (t - lt) : 0;
    lb = busy;
    lt = t;
    return r;
}

static int gpu_use(void) {
    char p[240], b[64];
    if (!H.gpu.dir[0])
        return -1;
    CAT(p, "%s/load", H.gpu.dir);
    if (rd(p, b, sizeof b) > 0)
        return atoi(b);
    CAT(p, "%s/device/utilisation", H.gpu.dir);
    return rdl(p, -1);
}

static long khz(const qp_freq *f, int cpu) {
    char p[240];
    CAT(p, "%s/%scur_freq", f->dir, cpu ? "scaling_" : "");
    return rdl(p, 0) / (cpu ? 1000 : 1000000);
}

static int hud_text(int l, char t[14][2][48]) {
    int n = 0;
    char p[240], b[32];
#define ADD(a, ...)                                                                                                    \
    do {                                                                                                               \
        CAT(t[n][0], "%s", a);                                                                                         \
        CAT(t[n][1], __VA_ARGS__);                                                                                     \
        n++;                                                                                                           \
    } while (0)
    if (l == 1) {
        ADD("", fps_now > 0 ? "%.0f FPS" : "-- FPS", fps_now);
        return n;
    }
    ADD("FPS", fps_now > 0 ? "%.0f" : "--", fps_now);
    if (l > 2) {
        long ct = temp_of("cpu"), gt = temp_of("gpu");
        char h1[16] = "", h2[16] = "";
        if (ct)
            CAT(h1, " %ld°", ct);
        if (gt)
            CAT(h2, " %ld°", gt);
        ADD("CPU", "%d%% %ld MHz%s", cpu_use(), H.n_cpu ? khz(&H.cpu[H.n_cpu - 1], 1) : 0, h1);
        int g = gpu_use();
        if (H.gpu.dir[0]) {
            if (g >= 0)
                ADD("GPU", "%d%% %ld MHz%s", g, khz(&H.gpu, 0), h2);
            else
                ADD("GPU", "%ld MHz%s", khz(&H.gpu, 0), h2);
        }
        long mt = 0, ma = 0;
        FILE *f = fopen("/proc/meminfo", "re");
        if (f) {
            while (fgets(p, sizeof p, f)) {
                sscanf(p, "MemTotal: %ld", &mt);
                sscanf(p, "MemAvailable: %ld", &ma);
            }
            fclose(f);
        }
        ADD("RAM", "%ld MB", (mt - ma) / 1024);
    }
    long mw = bat_ma * bat_mv / 1000;
    if (H.battery[0]) {
        char use[16] = "", left[24] = "";
        CAT(p, "%s/status", H.battery);
        rd(p, b, sizeof b);
        int chg = !strcmp(b, "Charging") || !strcmp(b, "Full");
        CAT(p, "%s/capacity", H.battery);
        long c = rdl(p, 0);
        CAT(p, "%s/charge_full", H.battery);
        long full = rdl(p, 0);
        if (mw > 0)
            CAT(use, " %s%ld.%ld W", chg ? "+" : "", mw / 1000, mw % 1000 / 100);
        if (ema > 20 && full > 100000) {
            long m = (chg ? 100 - c : c) / 100.f * (full / 1000.f) / ema * 60;
            CAT(left, " %ld:%02ld", m / 60, m % 60);
        }
        ADD("BATT", "%ld%%%s%s", c, use, left);
    }
    time_t w = time(0);
    struct tm *q = localtime(&w);
    ADD("", "%02d:%02d", q->tm_hour, q->tm_min);
    return n;
}

static int bat_chg;
static void show_note(const char *t);

/* how much each game takes, for the page "Battery use": added up here, written now and then */
static struct {
    char name[128];
    int64_t at;
    double sec, mws;
} U;

static void used_write(void) {
    if (U.sec >= 1 && *U.name)
        used_add(U.name, lround(U.sec), lround(U.mws / 3600));
    U.sec = U.mws = 0;
}

static void used_tick(const char *game, long mw) {
    int64_t t = now_us();
    double s = U.at ? (t - U.at) / 1e6 : 0;
    U.at = t;
    if (strcmp(game, U.name)) {
        used_write();
        CAT(U.name, "%s", game);
        return;
    }
    if (bat_chg || mw < 100 || s > 20 || !*game) /* charging, or it slept in between */
        return;
    U.sec += s;
    U.mws += mw * s;
    if (U.sec >= 300)
        used_write();
}

static void battery_read(void) {
    char p[220];
    if (!H.battery[0])
        return;
    CAT(p, "%s/current_now", H.battery);
    bat_ma = labs(rdl(p, 0)) / 1000;
    CAT(p, "%s/voltage_now", H.battery);
    bat_mv = rdl(p, 0) / 1000;
    ema = ema ? ema * .9f + bat_ma * .1f : bat_ma;
    static int told = 100;
    CAT(p, "%s/capacity", H.battery);
    long c = rdl(p, -1);
    CAT(p, "%s/status", H.battery);
    char b[24];
    rd(p, b, sizeof b);
    bat_chg = !strcmp(b, "Charging") || !strcmp(b, "Full");
    if (!strcmp(b, "Charging"))
        told = 100;
    else
        for (int i = 0; i < 3; i++) {
            int at[] = {20, 10, 5};
            if (c > 0 && c <= at[i] && told > at[i]) {
                told = at[i];
                char t[48];
                CAT(t, "Battery reached %d%%", at[i]);
                note_add(t, i ? "Save your game soon" : "");
                if (K.lowbat) {
                    long full, ma = ema;
                    char say[96];
                    CAT(p, "%s/charge_full", H.battery);
                    full = rdl(p, 0) / 1000;
                    long m = full > 100 && ma > 20 ? c * full * 60 / 100 / ma : 0;
                    if (m)
                        CAT(say, "Battery %ld%%, about %ld min left%s", c, m, i ? ". Save your game soon" : "");
                    else
                        CAT(say, "Battery %ld%%%s", c, i ? ". Save your game soon" : "");
                    show_note(say);
                }
            }
        }
}

/* --- auto power. The lock keeps the game from being faster than wanted; here the processor, the graphics chip and the
 * memory are lowered in turn, one step at a time, while the game keeps that speed. When it falls behind, the part that
 * was lowered last goes back and stays there for a while; without a clear culprit all of them go up. --- */
#define GOOD_S 5            /* seconds at full speed before the next step down */
#define BLAME_S 9           /* a drop within this time is the fault of the last step down */
#define REST_US 240000000LL /* then that part is left alone this long */

static struct {
    int at[QP_PARTS], top[QP_PARTS], floor_[QP_PARTS];
    int64_t floor_t[QP_PARTS];
    int good, bad, probe, turn, last, since;
    float natural;
    char game[128];
} A;

static int playing_ra;

/* --- power limit: the battery says how much the whole console uses; too much for a few seconds lowers one part, well
 * below it for a while gives one step back --- */
static struct {
    int cap[QP_PARTS], over, under, turn, rest, ready;
} PL;

static void set_power(void) {
    int autop = K.autop && *A.game, cap[QP_PARTS];
    power_extras(&H, K.want.over);
    fast_mark(&H, K.want.over);
    power_tops(&H, K.want.over, cap);
    if (K.tdp && !PL.ready) {
        memcpy(PL.cap, cap, sizeof cap);
        PL.ready = 1;
    }
    for (int i = 0; i < QP_PARTS; i++) {
        if (autop && A.at[i] < cap[i])
            cap[i] = A.at[i];
        if (K.tdp && PL.cap[i] < cap[i])
            cap[i] = PL.cap[i];
    }
    power_apply(&H, &K.want, autop || K.tdp ? cap : NULL);
}

static void limit_tick(long mw, int charging) {
    static const int step[] = TDP_STEPS;
    if (!K.tdp || charging || mw <= 0)
        return;
    int top[QP_PARTS], i = K.tdpw < 0 || K.tdpw > 6 ? 3 : K.tdpw;
    long most = step[i] * 100;
    power_tops(&H, K.want.over, top);
    if (!PL.ready)
        set_power();
    PL.over = mw > most ? PL.over + 1 : 0;
    PL.under = mw < most * 85 / 100 ? PL.under + 1 : 0;
    int d = PL.over >= 3 ? -1 : PL.under >= 15 + PL.rest ? 1 : 0;
    if (!d)
        return;
    if (d < 0 && PL.rest < 240)
        PL.rest += 15; /* it did not stay below it: wait longer before the next step up */
    PL.over = PL.under = 0;
    for (int n = 0; n < QP_PARTS; n++) {
        int k = PL.turn;
        PL.turn = (PL.turn + 1) % QP_PARTS;
        int to = PL.cap[k] + d;
        if (to < 0 || to > top[k])
            continue;
        PL.cap[k] = to;
        set_power();
        return;
    }
}

static void auto_reset(const char *game) {
    memset(&A, 0, sizeof A);
    power_extras(&H, K.want.over);
    power_tops(&H, K.want.over, A.top);
    memcpy(A.at, A.top, sizeof A.at);
    A.last = -1;
    CAT(A.game, "%s", game);
}

static const char *const CAP[QP_PARTS] = {"cap", "gcap", "mcap"};

/* what this game needed last time: a good place to stop the next time it is played */
static void save_floor(void) {
    char f[400], v[16], own[8];
    if (!*A.game)
        return;
    game_conf(A.game, f, sizeof f);
    if (conf_get(f, "own", own, sizeof own))
        return;
    for (int i = 0; i < QP_PARTS; i++) {
        CAT(v, "%d", A.at[i]);
        conf_put(f, CAP[i], v);
    }
}

static int raise_part(int i, int by, int64_t now) {
    if (A.at[i] >= A.top[i])
        return 0;
    A.at[i] = A.at[i] + by > A.top[i] ? A.top[i] : A.at[i] + by;
    A.floor_[i] = A.at[i];
    A.floor_t[i] = now;
    return 1;
}

static void lower_next(int64_t now) {
    for (int n = 0; n < QP_PARTS; n++) {
        int i = A.turn;
        A.turn = (A.turn + 1) % QP_PARTS;
        if (now - A.floor_t[i] > REST_US)
            A.floor_[i] = 0;
        if (A.at[i] > 0 && A.at[i] - 1 >= A.floor_[i]) {
            A.at[i]--;
            A.last = i;
            A.since = 0;
            set_power();
            return;
        }
    }
}

/* once a second with the frame rate; 0 = this program does not say, then nothing is touched */
static void auto_tick(float fps) {
    if (!K.autop || !*A.game || A.top[0] + A.top[1] < 1 || fps < 8 || ui_is_open())
        return;
    int64_t now = now_us();
    if (A.probe < 4) { /* first: how fast is it with full power (a 50 Hz game never makes 60) */
        if (!A.probe && memcmp(A.at, A.top, sizeof A.at)) {
            memcpy(A.at, A.top, sizeof A.at);
            set_power();
        }
        if (++A.probe > 1 && fps > A.natural)
            A.natural = fps;
        return;
    }
    float limit_ = playing_ra || !K.lock ? 1000 : K.fps; /* an emulator with fewer pictures runs in slow motion */
    float want = A.natural < limit_ ? A.natural : limit_;
    A.since++;
    if (fps < want - 1.6f) {
        A.good = 0;
        if (++A.bad < 2)
            return;
        A.bad = 0;
        int far = fps < want * .88f ? 2 : 1, up = 0;
        if (A.last >= 0 && A.since <= BLAME_S)
            up = raise_part(A.last, 1, now);
        else
            for (int i = 0; i < QP_PARTS; i++)
                up |= raise_part(i, far, now);
        A.last = -1;
        if (up) {
            set_power();
            save_floor();
        }
        return;
    }
    A.bad = 0;
    int lowered = memcmp(A.at, A.top, sizeof A.at) != 0;
    if (fps > A.natural + 2 && lowered && A.natural < limit_ - 2) {
        A.probe = 0; /* faster than ever seen: that was a loading screen; look again at full power */
        A.good = 0;
        return;
    }
    if (fps > A.natural)
        A.natural = fps;
    if (++A.good >= GOOD_S) {
        A.good = 0;
        lower_next(now);
    }
}

static void power_now(void) {
    char nm[128] = "", f[400], b[16];
    int pid, ra = 0, play = now_playing(nm, sizeof nm, &pid, &ra);
    playing_ra = ra;
    lock_set(play && !ra && K.lock ? K.fps : 0, play && !ra && K.tear);
    if (!K.autop || !play)
        *A.game = 0;
    else if (strcmp(nm, A.game)) {
        auto_reset(nm);
        game_conf(nm, f, sizeof f);
        for (int i = 0; i < QP_PARTS; i++)
            if (!conf_get(f, CAP[i], b, sizeof b) && atoi(b) > 0) {
                A.floor_[i] = atoi(b) - 1;
                A.floor_t[i] = now_us();
            }
    }
    set_power();
}

/* --- pictures: the panel is drawn upright in ordinary memory and turned while it is copied --- */
static void copy(const uint32_t *src, int sp, int w, int h, int X, int Y, qp_surf *d, int lw, int lh) {
    int dp = d->pitch / 4;
    for (int y = 0; y < h; y++) {
        int ly = Y + y;
        if (ly < 0 || ly >= lh)
            continue;
        int a = X < 0 ? -X : 0, b = X + w > lw ? lw - X : w;
        if (b <= a)
            continue;
        const uint32_t *s = src + y * sp;
        if (!H.rotate)
            memcpy(d->px + ly * dp + X + a, s + a, (b - a) * 4);
        else
            for (int x = a; x < b; x++) {
                int lx = X + x, px, py;
                if (H.rotate == 1) {
                    px = lh - 1 - ly;
                    py = lx;
                } else if (H.rotate == 2) {
                    px = lw - 1 - lx;
                    py = lh - 1 - ly;
                } else {
                    px = ly;
                    py = lw - 1 - lx;
                }
                d->px[py * dp + px] = s[x];
            }
    }
}

static void place(int lx, int ly, int w, int h, int *x, int *y) {
    if (H.rotate == 1) {
        *x = LH - ly - h;
        *y = lx;
    } else if (H.rotate == 2) {
        *x = LW - lx - w;
        *y = LH - ly - h;
    } else if (H.rotate == 3) {
        *x = ly;
        *y = LW - lx - w;
    } else {
        *x = lx;
        *y = ly;
    }
}

static int hud_draw(int *w, int *h) {
    char t[14][2][48];
    int n = hud_text(K.hud, t);
    if (n > 11)
        n = 11;
    ui_hud_size(K.hud, w, h);
    ui_hud(hudpx, LW, K.hud, t, n);
    return n;
}

static char note_[96];
static int64_t note_end;
static void ready_layer(void);
static int lvl = -1; /* what the small pictures were made for */

static int show_hud(void) {
    if (S.fd < 0)
        return -1;
    ready_layer();
    if (!S.plane)
        return -1;
    int w, h, want = note_end ? 0 : K.hud;
    if (note_end) {
        char t[14][2][48];
        CAT(t[0][1], "%.47s", note_);
        ui_hud_size(0, &w, &h);
        ui_hud(hudpx, LW, 0, t, 1);
    } else
        hud_draw(&w, &h);
    if (lvl != want) {
        for (int i = 0; i < 2; i++) {
            surf_free(&S, &small_[i]);
            if (surf_make(&S, &small_[i], H.rotate & 1 ? h : w, H.rotate & 1 ? w : h))
                return -1;
        }
        lvl = want;
    }
    si ^= 1;
    copy(hudpx, LW, w, h, 0, 0, &small_[si], w, h);
    int x, y;
    int off = note_end ? 8 * LH / 480 : 0;
    place(off, off, w, h, &x, &y);
    hud_up = 1;
    return surf_show(&S, &small_[si], x, y);
}

static int remake(void) {
    for (int i = 0; i < 2; i++) {
        surf_free(&S, &big[i]);
        if (surf_make(&S, &big[i], S.w, S.h))
            return -1;
    }
    return 0;
}

/* before anything is shown: is our layer still free? A game may have taken it, and may have given it back */
static void ready_layer(void) {
    if (S.shown || (S.plane && !scr_busy(&S)) || !S.n_cand)
        return;
    int had = S.plane != 0;
    scr_probe(&S);
    if (had != (S.plane != 0))
        remake();
}

static int show_panel(void) {
    static int hw, hh;
    static int64_t ht;
    ui_draw(pan, ui_width());
    bi ^= 1;
    qp_surf *b = &big[bi];
    memset(b->px, 0, b->size);
    if (!S.plane)
        for (size_t i = 0; i < b->size / 4; i++)
            b->px[i] = 0xff08090b;
    if (K.hud && S.plane) {
        if (now_us() - ht > 900000) {
            hud_draw(&hw, &hh);
            ht = now_us();
        }
        copy(hudpx, LW, hw, hh, 0, 0, b, LW, LH);
    }
    copy(pan, ui_width(), ui_width(), LH, ui_slide(), 0, b, LW, LH);
    up_ = 1;
    hud_up = 0;
    return surf_show(&S, b, 0, 0);
}

/* --- opening, closing --- */
/* The screen device is only held while something of ours is on it. When the last program lets go of it, the kernel puts
 * the picture back in order; with us still holding on that never happened: the console kills its loading picture before
 * each game, the screen stayed off, and RetroArch crashed on that. So it is let go as soon as the program we draw over
 * does. */
static int own_pid, own_fd;
static int64_t own_t, own_look;

static void rest(void) {
    if (S.fd < 0)
        return;
    scr_halt = 1;
    __sync_synchronize();
    while (fps_busy)
        usleep(1000);
    scr_hide(&S);
    for (int i = 0; i < 2; i++) {
        surf_free(&S, &big[i]);
        surf_free(&S, &small_[i]);
    }
    lvl = -1;
    hud_up = 0;
    scr_close(&S);
    own_pid = 0;
    own_t = 0;
}

static int wake(void) {
    if (S.fd >= 0)
        return 0;
    int w = S.w, h = S.h;
    uint32_t c = S.crtc;
    if (scr_open(&S, 0)) {
        S.w = w;
        S.h = h;
        S.crtc = c;
        fputs("no picture to draw over\n", stderr);
        return -1;
    }
    if (S.w != w || S.h != h || S.crtc != c) {
        fputs("the picture moved to another screen\n", stderr);
        close(S.fd);
        S.fd = -1;
        setenv("QP_OPEN", "1", 1);
        bye = 3;
        return -1;
    }
    scr_probe(&S);
    if (remake()) {
        fputs("no memory for the picture\n", stderr);
        rest();
        return -1;
    }
    scr_halt = 0;
    return 0;
}

static int loading(int pid) {
    char p[40], c[20];
    CAT(p, "/proc/%d/comm", pid);
    return rd(p, c, sizeof c) <= 0 || !strcmp(c, "ffplay") || !strcmp(c, "mpv");
}

/* numbers and messages: over a program that has had the screen for two seconds, never over a loading picture */
static void hold_screen(int64_t t) {
    int want = K.hud || K.autop || note_end;
    if (S.fd >= 0) {
        if (!want || !scr_owned(own_pid, own_fd))
            rest();
        return;
    }
    if (!want || t - own_look < 700000)
        return;
    own_look = t;
    int f = 0, p = scr_owner_at(&f);
    if (p && loading(p))
        p = 0;
    if (!p || p != own_pid || f != own_fd) {
        own_pid = p;
        own_fd = f;
        own_t = t;
        return;
    }
    if (t - own_t > 2000000 && !wake() && (K.hud || note_end))
        show_hud();
}

static void resume_game(void) {
    if (paused_pid) {
        thaw(paused_pid);
        paused_pid = 0;
        unlink(FROZEN);
    }
}

static void set_dark(int on) {
    char p[200];
    CAT(p, "%s/bl_power", H.backlight);
    if (on) {
        if (wr(p, "4")) {
            CAT(p, "%s/brightness", H.backlight);
            was_bright = rdl(p, 0);
            wr(p, "0");
        }
    } else {
        wr(p, "0");
        if (was_bright) {
            char b[16];
            CAT(b, "%d", was_bright);
            CAT(p, "%s/brightness", H.backlight);
            wr(p, b);
            was_bright = 0;
        }
    }
    dark = on;
}

static void open_panel(void) {
    char game[128];
    int pid, ra;
    /* Start alone opens the console's own menu before the second button is down; Start once more closes that again */
    int e = pad_take(&P, now_playing(game, sizeof game, &pid, &ra) ? 0 : H.code[QB_START]);
    if (e) {
        fprintf(stderr, "pad busy %d\n", e);
        return;
    }
    if (wake()) {
        pad_give(&P);
        return;
    }
    own_pid = scr_owner_at(&own_fd);
    ready_layer();
    load_conf();
    if (K.pause && S.plane) {
        char nm[128];
        int pid, ra;
        if (now_playing(nm, sizeof nm, &pid, &ra) && !freeze(pid)) {
            paused_pid = pid;
            int f = open(FROZEN, O_CREAT | O_TRUNC | O_WRONLY | O_NOFOLLOW, 0600);
            char b[16];
            CAT(b, "%d", pid);
            if (f >= 0) {
                if (write(f, b, strlen(b)) < 0) {
                }
                close(f);
            }
        }
    }
    ui_open();
    start("status", 0, 0);
}

static void show_note(const char *t) {
    if (!S.plane && S.fd >= 0)
        return;
    CAT(note_, "%s", t);
    note_end = now_us() + 9000000;
    if (ui_is_open())
        ui_say(t);
    else if (!dark)
        show_hud();
}

static void run_self(const char *a, const char *b, const char *c);

static void closed(void) {
    unlink(OPENED);
    if ((K.hud || note_end) && S.plane)
        show_hud();
    else
        scr_hide(&S);
    up_ = 0;
    resume_game();
    if (!dark)
        pad_give(&P);
    run_self("sound", "note", 0);
    if (*after)
        after_at = now_us() + 120000;
}

static void quit(int s) {
    (void)s;
    bye = 1;
}

static void ask_open(int s) {
    (void)s;
    if (!ui_is_open()) /* asked while it is open, it would come back right after closing */
        asked = 1;
} /* "Quick Panel" in Tools, for when the buttons do not open it */

static pid_t kid[8];

static void born(pid_t k) {
    for (int i = 0; i < 8 && k > 0; i++)
        if (!kid[i]) {
            kid[i] = k;
            return;
        }
}

static void reap(void) {
    for (int i = 0; i < 8; i++)
        if (kid[i] && waitpid(kid[i], 0, WNOHANG) != 0)
            kid[i] = 0;
}

static void run_self(const char *a, const char *b, const char *c) {
    pid_t k = fork();
    if (k)
        born(k);
    if (!k) {
        char e[200];
        ssize_t n = readlink("/proc/self/exe", e, 199);
        if (n > 0)
            e[n] = 0;
        execl(e, e, a, b, c, (char *)0);
        _exit(127);
    }
}

static void run_do(const char *what) {
    run_self("do", what, 0);
}

static void system_do(const char *a, const char *b, const char *c) {
    pid_t k = fork();
    if (k)
        born(k);
    if (!k) {
        execlp(a, a, b, c, (char *)0);
        _exit(127);
    }
}

/* Wi-Fi and Bluetooth cost power while they look for something: off after five minutes without a connection. Only files
 * the kernel keeps are read here, so looking costs nothing. They come back with their switch on the panel (or any other
 * tool). */
static int wifi_used(void) {
    glob_t g;
    int up = 0;
    if (glob("/sys/class/net/*/wireless", 0, 0, &g))
        return 0;
    for (size_t i = 0; i < g.gl_pathc; i++) {
        char b[24], p[160];
        CAT(p, "%.*s/operstate", (int)(strrchr(g.gl_pathv[i], '/') - g.gl_pathv[i]), g.gl_pathv[i]);
        up |= rd(p, b, sizeof b) > 0 && !strcmp(b, "up");
    }
    globfree(&g);
    return up;
}

static int bt_used(void) {
    glob_t g;
    int r = !glob("/sys/class/bluetooth/hci*:*", 0, 0, &g);
    if (r)
        globfree(&g);
    return r;
}

/* --- the recorder of the last half minute runs beside a game while that is switched on (clip.c) --- */
static pid_t clip_pid;

static void clip_keep(const char *game) {
    static char of[128];
    int st;
    if (clip_pid > 0 && waitpid(clip_pid, &st, WNOHANG) == clip_pid) {
        clip_pid = 0;
        unlink(CLIP_PID);
        if (WIFEXITED(st) && WEXITSTATUS(st) == 3)
            close(open(CLIP_NOT, O_CREAT | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0644));
    }
    int want = K.clip && *game && !dark && access(CLIP_NOT, F_OK);
    if (clip_pid > 0 && (!want || strcmp(of, game))) {
        kill(clip_pid, SIGTERM);
        waitpid(clip_pid, 0, 0);
        clip_pid = 0;
        unlink(CLIP_PID);
    }
    if (!want || clip_pid > 0)
        return;
    CAT(of, "%s", game);
    clip_pid = fork();
    if (!clip_pid) {
        char e[200];
        ssize_t n = readlink("/proc/self/exe", e, 199);
        e[n > 0 ? n : 0] = 0;
        execl(e, e, "clipd", of, (char *)0);
        _exit(127);
    }
    FILE *f = fopen(CLIP_PID, "we");
    if (f) {
        fprintf(f, "%d\n", (int)clip_pid);
        fclose(f);
    }
}

static void idle_radios(int64_t t) {
    static int64_t since[2];

    static const struct {
        const char *type, *key, *say;
    } R[2] = {{"wlan", "wifiidle", "Wi-Fi was turned off"}, {"bluetooth", "btidle", "Bluetooth was turned off"}};

    for (int i = 0; i < 2; i++) {
        char v[8];
        if (!radio_on(R[i].type) || (i ? bt_used() : wifi_used()) || ui_is_open() ||
            (!conf_get(CONF, R[i].key, v, sizeof v) && !atoi(v))) {
            since[i] = 0;
            continue;
        }
        if (!since[i])
            since[i] = t;
        if (t - since[i] < IDLE_S * 1000000LL)
            continue;
        since[i] = 0;
        fprintf(stderr, "%s: nothing connected\n", R[i].say);
        note_add(R[i].say, "Nothing was connected for 5 minutes");
        run_self("radio", R[i].type, "off");
    }
}

/* the chosen strength and sleep, again after every new connection: NetworkManager and the console set their own */
static int wifi_soon; /* how many more times, once in each 5 s round */

static void wifi_keep(void) {
    static int was, rounds;
    int up = wifi_used();
    if (up && !was)
        wifi_soon = 3;
    was = up;
    char v[8];
    if (!up || (conf_get(CONF, "wifitx", v, sizeof v) && conf_get(CONF, "wifips", v, sizeof v)))
        return;
    if (wifi_soon > 0 || ++rounds >= 12) {
        wifi_soon -= wifi_soon > 0;
        rounds = 0;
        run_self("wifi", "power", 0);
    }
}

/* "off while you play": back on afterwards, but only if it was this that turned it off */
#define WIFI_GAME "/dev/shm/quickpanel.wifigame"

static void wifi_game(const char *game, int ra) {
    char v[8];
    if (*game && ra && !conf_get(CONF, "wifigame", v, sizeof v) && atoi(v) && radio_on("wlan")) {
        close(open(WIFI_GAME, O_CREAT | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0600));
        run_self("radio", "wlan", "off");
    } else if (!*game && !unlink(WIFI_GAME))
        run_self("radio", "wlan", "on");
}

static int cap_on;
static int64_t cap_end;
static int cap_c[QP_KEYS], cap_n, cap_a[QP_KEYS], cap_an;

static int same_keys(void) {
    if (cap_an != cap_n)
        return 0;
    for (int i = 0; i < cap_n; i++) {
        int f = 0;
        for (int k = 0; k < cap_n; k++)
            f |= cap_a[k] == cap_c[i];
        if (!f)
            return 0;
    }
    return 1;
}

static void capture_step(void) {
    int c[QP_KEYS], n = 0, all = 0;
    for (int k = 0; k < 768; k++)
        if (P.down[k / 8] >> (k % 8) & 1) {
            all++;
            if (n < QP_KEYS)
                c[n++] = k;
        }
    if (all <= QP_KEYS && n > cap_n) {
        cap_n = n;
        memcpy(cap_c, c, sizeof c);
    }
    if ((cap_n && !all) || now_us() > cap_end) {
        cap_on = 0;
        if (!cap_n) {
            ui_say("Nothing was pressed, not changed");
            return;
        }
        if (!cap_an) {
            cap_an = cap_n;
            memcpy(cap_a, cap_c, sizeof cap_a);
            cap_on = 1;
            cap_n = 0;
            cap_end = now_us() + 8000000;
            ui_say("Now the same buttons once more");
            return;
        }
        if (!same_keys()) {
            ui_say("Those were different buttons, nothing was changed");
            return;
        }
        char t[64] = "";
        for (int i = 0; i < cap_n; i++) {
            const char *nm = 0;
            for (int b = 0; b < QB_N; b++)
                if (H.code[b] == cap_c[i])
                    nm = qb_name[b];
            char w[24];
            if (nm)
                CAT(w, "%s", nm);
            else
                CAT(w, "%d", cap_c[i]);
            size_t u = strlen(t);
            snprintf(t + u, sizeof t - u, "%s%s", u ? "+" : "", w);
        }
        if (cap_n == 1 && cap_c[0] != H.code[QB_FN] && cap_c[0] != H.code[QB_L3] && cap_c[0] != H.code[QB_R3]) {
            ui_say("One button alone only works with the menu or stick buttons");
            return;
        }
        conf_put(CONF, "combo", t);
        load_conf();
        char m[120];
        CAT(m, "The panel now opens with %s", t);
        ui_say(m);
        ui_reload();
    }
}

/* the screen's own colour table; it is let go again right after, see rest() */
static void night_now(void) {
    static int is;
    if (is == (K.night != 0))
        return;
    int held = S.fd >= 0;
    if (!held && wake())
        return;
    if (scr_night(&S, K.night ? 100 : 0))
        ui_say("This screen has no night mode");
    is = K.night != 0;
    if (!held && !ui_is_open())
        rest();
}

static void new_conf(void) {
    int turn = K.turn, text = K.text;
    load_conf();
    wifi_soon = 1;
    night_now();
    memset(&PL, 0, sizeof PL);
    *A.game = 0; /* auto power starts again with the new wishes */
    power_now();
    fps_want = (K.hud || K.autop) && S.plane;
    if (K.text != text)
        lvl = -1; /* the numbers over the game have another size now */
    if (K.turn != turn)
        bye = 3; /* another picture size: start again */
}

static void answer(job *j) {
    j->buf[j->n] = 0;
    if (!strcmp(j->page, "status")) {
        int c, ch, e, w, nw, hl;
        if (sscanf(j->buf, "ST\t%d\t%d\t%d\t%d\t%d\t%d", &c, &ch, &e, &w, &nw, &hl) == 6) {
            home = hl;
            ui_homelab(hl > 0);
            if (ui_is_open() && w && hl < 2 && (!looked || now_us() - looked > 60000000)) {
                looked = now_us();
                start("find", 0, 0);
            }
            ui_status s = {"", "", c, ch, e, w, nw};
            time_t t = time(0);
            struct tm *q = localtime(&t);
            CAT(s.time, "%02d:%02d", q->tm_hour, q->tm_min);
            if (c >= 0)
                CAT(s.bat, "%d%%", c);
            ui_status_set(&s);
            static int up = -1;
            if (up >= 0 && up != w && ui_is_open())
                ui_reload(); /* "Connecting" on the page is over now, or the connection is */
            up = w;
        }
        return;
    }
    if (!strcmp(j->page, "find")) {
        start("status", 0, 0);
        return;
    }
    if (!j->set) {
        ui_fill(j->page, j->buf);
        return;
    }
    char *pg = strstr(j->buf, "PAGE\n");
    if (pg && (pg == j->buf || pg[-1] == '\n')) {
        ui_fill(j->page, pg + 5);
        return;
    }
    for (char *sv, *l = strtok_r(j->buf, "\n", &sv); l; l = strtok_r(0, "\n", &sv)) {
        if (!strncmp(l, "M\t", 2))
            ui_say(l + 2);
        else if (!strncmp(l, "B\t", 2))
            continue; /* was shown while it ran */
        else if (!strncmp(l, "P\t", 2))
            ui_goto(l + 2);
        else if (!strcmp(l, "R")) {
            if (!strcmp(ui_now(), j->page))
                ui_reload();
            start("status", 0, 0);
        } else if (!strncmp(l, "D\t", 2)) {
            CAT(after, "%s", l + 2);
            if (!strcmp(after, "nothing"))
                *after = 0;
            ui_shut();
        } else if (!strncmp(l, "Z\t", 2)) {
            const char *z = l + 2;
            if (!strcmp(z, "conf")) {
                new_conf();
            } else if (!strcmp(z, "capture")) {
                cap_on = 1;
                cap_n = cap_an = 0;
                cap_end = now_us() + 6000000;
                ui_say("Hold 1 to 3 buttons together, then let go");
            } else if (!strcmp(z, "dark")) {
                dark = 1;
                ui_shut();
                set_dark(1);
            } else if (!strcmp(z, "sleep") || !strcmp(z, "es")) {
                CAT(after, "!%s", z);
                ui_shut();
            }
        }
    }
}

static void jobs(void) {
    for (int i = 0; i < 8; i++) {
        job *j = &J[i];
        if (!j->pid)
            continue;
        for (;;) {
            char junk[512];
            int room = sizeof j->buf - 1 - j->n;
            ssize_t r = read(j->fd, room > 0 ? j->buf + j->n : junk, room > 0 ? (size_t)room : sizeof junk);
            if (r > 0) {
                if (room > 0)
                    j->n += r;
                j->buf[j->n] = 0;
                for (char *l = j->buf; j->set && (l = strstr(l, "B\t")); l++) { /* how far it is */
                    char *e = strchr(l, '\n');
                    if (!e || (l > j->buf && l[-1] != '\n'))
                        continue;
                    char now[40];
                    CAT(now, "%.*s", (int)(e - l - 2), l + 2);
                    ui_busy(j->page, j->id, now);
                }
                continue;
            }
            if (r < 0 && errno == EAGAIN) {
                if (now_us() - j->t < 150000000LL)
                    break;
                kill(-j->pid, SIGKILL);
            }
            close(j->fd);
            int st = 0;
            waitpid(j->pid, &st, 0);
            j->pid = 0;
            if (j->set)
                ui_busy(j->page, j->id, 0);
            int un = WIFEXITED(st) && WEXITSTATUS(st) == 127;
            if (un)
                ui_say("This plugin does not start");
            answer(j);
            if (late.on && j->set && !strcmp(j->page, late.page) && !strcmp(j->id, late.id)) {
                late.on = 0;
                start(late.page, late.id, late.val);
            }
            break;
        }
    }
}

static int btn(int c) {
    static const int m[][2] = {{QB_UP, UK_UP}, {QB_DOWN, UK_DOWN}, {QB_LEFT, UK_LEFT}, {QB_RIGHT, UK_RIGHT},
                               {QB_A, UK_A},   {QB_B, UK_B},       {QB_X, UK_X},       {QB_Y, UK_Y},
                               {QB_L1, UK_L},  {QB_R1, UK_R},      {QB_L2, UK_L},      {QB_R2, UK_R}};
    for (unsigned i = 0; i < sizeof m / sizeof *m; i++)
        if (H.code[m[i][0]] && H.code[m[i][0]] == c) {
            int k = m[i][1];
            if (K.swap && k >= UK_A && k <= UK_Y)
                k = k == UK_A ? UK_B : k == UK_B ? UK_A : k == UK_X ? UK_Y : UK_X;
            return k;
        }
    return -1;
}

static struct {
    int lo, mid, hi, ok;
    float v;
} AX[2];

static int hat[2];

static void inputs(void) {
    int t, c, v, r;
    while ((r = pad_event(&P, &t, &c, &v)) == 1) {
        if (dark) {
            if (t == EV_KEY && v == 1) {
                set_dark(0);
                if (!ui_is_open())
                    pad_give(&P);
            }
            continue;
        }
        if (cap_on)
            continue;
        if (t == EV_KEY && v < 2) {
            int k = btn(c);
            if (k >= 0)
                ui_key(k, v);
        } else if (t == EV_ABS) {
            if (c == ABS_X || c == ABS_Y) {
                int i = c == ABS_Y;
                if (AX[i].ok) {
                    AX[i].v = v > AX[i].mid ? (float)(v - AX[i].mid) / (AX[i].hi - AX[i].mid)
                                            : -(float)(AX[i].mid - v) / (AX[i].mid - AX[i].lo);
                    ui_stick(AX[0].v, AX[1].v);
                }
            } else if (c == ABS_HAT0X || c == ABS_HAT0Y) {
                int i = c == ABS_HAT0Y, o = hat[i];
                int a = i ? UK_UP : UK_LEFT, b = i ? UK_DOWN : UK_RIGHT;
                hat[i] = v;
                if (o)
                    ui_key(o < 0 ? a : b, 0);
                if (v)
                    ui_key(v < 0 ? a : b, 1);
            }
        }
    }
    if (cap_on)
        capture_step();
    if (r < 0) {
        bye = 2;
    }
}

static void ppm(const char *f) {
    FILE *o = fopen(f, "wb");
    if (!o)
        return;
    fprintf(o, "P6 %d %d 255\n", ui_width(), LH);
    for (int i = 0; i < ui_width() * LH; i++) {
        fputc(pan[i] >> 16, o);
        fputc(pan[i] >> 8, o);
        fputc(pan[i], o);
    }
    fclose(o);
}

static int daemon_main(int n, char **a) {
    int shot = n > 4 && !strcmp(a[1], "shot");
    setvbuf(stderr, 0, _IOLBF, 0);
    struct sigaction sa = {.sa_handler = quit};
    sigaction(SIGTERM, &sa, 0);
    sigaction(SIGINT, &sa, 0);
    sigaction(SIGHUP, &sa, 0);
    sa.sa_handler = ask_open;
    sigaction(SIGUSR1, &sa, 0);
    unlink(OPENED);
    signal(SIGPIPE, SIG_IGN);
    char b[32];
    if (rd(FROZEN, b, sizeof b) > 0) {
        thaw(atoi(b));
        unlink(FROZEN);
    } /* a game left paused by a crash goes on */
    for (int i = 0;; i++) {
        qp_detect(&H);
        if (H.pad[0] && !scr_open(&S, 0))
            break;
        if (S.fd >= 0)
            close(S.fd);
        S.fd = -1;
        if (i > 30 || bye) {
            fputs("no buttons or no screen found\n", stderr);
            return 1;
        }
        sleep(2);
    }
    if (!conf_get(CONF, "turn", b, sizeof b) && atoi(b) > 0)
        H.rotate = (atoi(b) - 1) & 3; /* set by hand, where the console says nothing or something wrong */
    if (S.outside)
        H.rotate = 0;
    scr_probe(&S);
    fast_check();
    power_remember(&H);
    LW = H.rotate & 1 ? S.h : S.w;
    LH = H.rotate & 1 ? S.w : S.h;
    if (pad_open(&P, H.pad)) {
        fputs("cannot read the buttons\n", stderr);
        return 1;
    }
    ui_calls c = {c_ask, c_set};
    char fd[300], e[200];
    ssize_t k = readlink("/proc/self/exe", e, 199);
    e[k > 0 ? k : 0] = 0;
    *strrchr(e, '/') = 0;
    CAT(fd, "%s/fonts", e);
    if (ui_init(LW, LH, fd, c)) {
        fputs("no font\n", stderr);
        return 1;
    }
    pan = calloc(LW * LH, 4); /* the panel is never wider than the screen */
    hudpx = calloc(LW * LH, 4);
    for (int i = 0; i < 2; i++)
        if (surf_make(&S, &big[i], S.w, S.h)) {
            fputs("no memory for the picture\n", stderr);
            return 1;
        }
    for (int i = 0; i < 2; i++) {
        AX[i].ok = !pad_abs(&P, i ? ABS_Y : ABS_X, &AX[i].lo, &AX[i].mid, &AX[i].hi);
    }
    {
        static const char *cn[] = {"brightness", "contrast", "saturation", "hue"};
        for (int i = 0; i < 4; i++) {
            char ck[24], cv[8];
            CAT(ck, "col_%s", cn[i]);
            if (!conf_get(CONF, ck, cv, sizeof cv))
                scr_colour(&S, cn[i], atoi(cv));
        }
    }
    for (int i = 0; i < 2; i++)
        surf_free(&S, &big[i]);
    rest();
    old_conf();
    load_conf();
    night_now();
    power_now();
    fps_want = (K.hud || K.autop) && S.plane;
    pthread_t th;
    pthread_create(&th, 0, fps_main, 0);
    fprintf(stderr, "ready: %s, %dx%d, %s, opens with %s\n", H.pad_name, LW, LH, S.why, K.combo);
    start("status", 0, 0);
    if (!shot)
        run_self("radio", "settle", 0);
    int64_t sec = 0, stat_t = 0, slow = 0, until = 0;
    int seen = 0, shown = 0;
    if (getenv("QP_OPEN")) {
        unsetenv("QP_OPEN");
        open_panel();
    }
    if (shot) {
        open_panel();
        until = now_us() + atoi(a[3]) * 1000000LL;
    }
    while (!bye) {
        int64_t t = now_us();
        if (shot) {
            if (t > until) {
                ppm(a[2]);
                break;
            }
            if (!shown && t > until - (atoi(a[3]) - 1) * 1000000LL) {
                shown = 1;
                if (strcmp(a[4], "quick"))
                    ui_goto(a[4]);
            }
        }
        if (ui_is_open()) {
            if (own_pid && !scr_owned(own_pid, own_fd)) {
                ui_shut();
                for (int i = 0; i < 60; i++)
                    ui_step(t + i * 50000);
                closed();
                rest();
                continue;
            } /* what was under the panel ended */
            inputs();
            jobs();
            int mv = ui_step(now_us());
            if (!ui_is_open()) {
                closed();
                continue;
            }
            int r = show_panel();
            if (r && S.plane) {
                scr_hide(&S);
                S.plane = 0;
                if (!remake())
                    r = show_panel();
            } /* the layer says no after all: show it over a frozen picture */
            if (r) {
                fprintf(stderr, "screen refused %d\n", r);
                ui_shut();
                for (int i = 0; i < 60; i++)
                    ui_step(now_us() + i * 50000);
                closed();
                continue;
            }
            if (!mv) {
                struct pollfd f[9] = {{P.fd, POLLIN, 0}};
                int m = 1;
                for (int i = 0; i < 8; i++)
                    if (J[i].pid)
                        f[m++] = (struct pollfd){J[i].fd, POLLIN, 0};
                poll(f, m, 100);
            } else
                scr_vsync(&S);
            if (t - stat_t > 10000000) {
                stat_t = t;
                start("status", 0, 0);
            }
        } else if (dark) {
            rest();
            struct pollfd f = {P.fd, POLLIN, 0};
            poll(&f, 1, 1000);
            inputs();
        } else {
            jobs();
            if (*after && t > after_at) {
                if (!strcmp(after, "!sleep"))
                    system_do("systemctl", "suspend", 0);
                else if (!strcmp(after, "!es"))
                    system_do("systemctl", "restart", "emulationstation");
                else
                    run_do(after);
                *after = 0;
            }
            hold_screen(t);
            int w = S.fd >= 0 ? 100 : K.hud || K.autop || note_end ? 250 : 3000;
            if (*after)
                w = 60;
            int r = asked ? 1 : pad_wait(&P, w);
            if (r == 1) {
                if (asked) {
                    asked = 0;
                    int o = open(OPENED, O_CREAT | O_TRUNC | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0644);
                    if (o >= 0)
                        close(o);
                }
                open_panel();
                if (!ui_is_open())
                    unlink(OPENED);
            } else if (r < 0) {
                fputs("the buttons went away\n", stderr);
                bye = 2;
                break;
            }
        }
        t = now_us();
        if (t - sec > 1000000 && (K.hud || K.autop || K.tdp)) {
            sec = t;
            battery_read();
            limit_tick(bat_ma * bat_mv / 1000, bat_chg);
            if (fps_n != seen) {
                seen = fps_n;
                auto_tick(fps_now);
            }
            if (K.hud && S.plane && !ui_is_open() && !dark)
                show_hud();
            else if (!K.hud && !note_end && hud_up) {
                scr_hide(&S);
                hud_up = 0;
            }
        }
        {
            char nb[96];
            if (!access(BANNER, F_OK) && rd(BANNER, nb, sizeof nb) > 0) {
                unlink(BANNER);
                show_note(nb);
            }
            if (note_end && t > note_end) {
                note_end = 0;
                if (!ui_is_open() && !K.hud) {
                    scr_hide(&S);
                    hud_up = 0;
                }
            }
        }
        if (!K.hud && !note_end && hud_up && !ui_is_open()) {
            scr_hide(&S);
            hud_up = 0;
        }
        if (t - slow > 5000000) {
            slow = t;
            if (!ui_is_open() && !dark && !shot && S.fd >= 0 && scr_moved(&S)) {
                fputs("the picture moved to another screen\n", stderr);
                bye = 3;
            }
            if (S.fd >= 0 && !S.plane && S.n_cand && !ui_is_open() && (K.hud || K.autop)) {
                ready_layer();
                fps_want = S.plane != 0;
            }
            if (!K.hud && !K.autop && !K.tdp)
                battery_read();
            reap();
            if (!shot) {
                idle_radios(t);
                wifi_keep();
            }
            if (!ui_is_open() && !shot) {
                if (conf_time() != conf_seen)
                    new_conf(); /* changed in the Homelab Retro app */
                if (radio_check())
                    run_self("radio", radio_was_cut("wlan") ? "wlan" : "bluetooth", "on");
            }
            static char last[128];
            static int64_t since;
            static int told;
            char nm[128] = "";
            int pid, ra;
            now_playing(nm, sizeof nm, &pid, &ra);
            if (!shot) {
                static unsigned sound;
                static int again;
                unsigned s = sound_sign();
                if (s != sound) /* earbuds need a moment until the sound really goes there */
                    again = sound ? 3 : 1;
                sound = s;
                if (again && again-- != 3)
                    run_self("sound", "follow", 0);
                used_tick(nm, bat_ma * bat_mv / 1000);
                if (!*nm)
                    state_pictures();
                clip_keep(nm);
            }
            if (strcmp(nm, last)) {
                if (!shot)
                    wifi_game(nm, ra);
                CAT(last, "%s", nm);
                since = t;
                told = 0;
                if (!ui_is_open()) {
                    load_conf();
                    fps_want = (K.hud || K.autop) && S.plane;
                    power_now();
                }
            }
            static const int R[] = {0, 30, 60, 120};
            int rm = K.remind > 0 && K.remind < 4 ? R[K.remind] : 0;
            if (rm && *last && (t - since) / 60000000LL / rm > told) {
                told++;
                char m[96];
                CAT(m, "You have played %d min. Time for a break?", rm * told);
                show_note(m);
                note_add("Time for a break", last);
            }
        }
    }
    used_write();
    clip_keep("");
    ui_shut();
    resume_game();
    scr_hide(&S);
    if (dark)
        set_dark(0);
    if (P.grabbed)
        pad_give(&P);
    power_extras(&H, 0);
    power_apply(&H, &(qp_want){.cpu = 3}, NULL);
    fast_mark(&H, 0);
    lock_set(0, 0);
    rest();
    if (bye == 3) {
        if (!getenv("QP_OPEN"))
            sleep(2);
        char x[200];
        ssize_t q = readlink("/proc/self/exe", x, 199);
        if (q > 0) {
            x[q] = 0;
            execv(x, a);
        }
    }
    return bye >= 2;
}

int main(int n, char **a) {
    if (n > 1 && (!strcmp(a[1], "daemon") || !strcmp(a[1], "shot")))
        return daemon_main(n, a);
    if (n > 1 && !strcmp(a[1], "fps")) {
        float f, w;
        if (scr_open(&S, 0))
            return 1;
        int ms = n > 2 ? atoi(a[2]) : 2000;
        int r = scr_fps(&S, n > 3 ? (uint32_t)atoi(a[3]) : 0, ms, &f, &w);
        printf("{\"ok\":%s,\"fps\":%.1f,\"longest_ms\":%.1f,\"screen_hz\":%d}\n", r ? "false" : "true", f, w, S.hz);
        scr_close(&S);
        return !!r;
    }
    qp_detect(&H);
    if (n > 2 && !strcmp(a[1], "clipd"))
        return clip_main(&H, a[2]);
    return page_cli(&H, n - 1, a + 1);
}
