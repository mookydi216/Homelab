/* The panel's own pages, in the text form ui.h explains, and what happens when a line is changed.
 *   qp page ID            the page          qp set ID LINE [VALUE]   (a typed text comes in QP_VALUE, not on the
 * command line) Answers: M text = say it, P page = open it, R = read the page again, D what = close the panel, then do
 * it in the game, Z what = something only the running panel can do. Built together with act.c, whose helpers it uses.
 */
#include "act.c"
#include <linux/input.h>
#include <sys/ioctl.h>
#include <ifaddrs.h>
#include <arpa/inet.h>
#include <net/if.h>
#include <sys/socket.h>
#include <sys/statvfs.h>
#include "conf.h"
#include "lock.h"
#define DIRC HOME "/.config/quickpanel"

static void mkconf(void) {
    mkdir(DIRC, 0755);
    if (owner(DIRC)) {
    }
    mkdir(DIRC "/games", 0755);
    if (owner(DIRC "/games")) {
    }
}

int conf_get(const char *file, const char *key, char *o, size_t n) {
    FILE *f = fopen(file, "re");
    char l[256];
    size_t k = strlen(key);
    *o = 0;
    if (!f)
        return -1;
    while (fgets(l, sizeof l, f))
        if (!strncmp(l, key, k) && l[k] == '=') {
            l[strcspn(l, "\n")] = 0;
            snprintf(o, n, "%s", l + k + 1);
            fclose(f);
            return 0;
        }
    fclose(f);
    return -1;
}

int conf_put(const char *file, const char *key, const char *val) {
    mkconf();
    static char b[8192];
    size_t used = 0, k = strlen(key);
    b[0] = 0;
    FILE *f = fopen(file, "re");
    char l[256];
    if (f) {
        while (fgets(l, sizeof l, f))
            if (strncmp(l, key, k) || l[k] != '=')
                used += snprintf(b + used, used < sizeof b ? sizeof b - used : 0, "%s", l);
        fclose(f);
    }
    if (used > sizeof b - 300)
        return -1;
    if (val)
        snprintf(b + used, sizeof b - used, "%s=%s\n", key, val);
    char t[400];
    CAT(t, "%s.new", file);
    f = fopen(t, "we");
    if (!f)
        return -1;
    int bad = fputs(b, f) < 0;
    bad |= fclose(f) != 0;
    if (owner(t)) {
    }
    return bad || rename(t, file) ? -1 : 0;
}

/* what is running: RetroArch game, another program (PortMaster), or nothing (the menu) */
int now_playing(char *name, size_t n, int *pid, int *ra) {
    char core[96] = "", rom[1024] = "";
    *ra = 0;
    *name = 0;
    if (ra_game(pid, core, sizeof core, rom, sizeof rom)) {
        *ra = 1;
        char *s = strrchr(rom, '/');
        snprintf(name, n, "%s", s ? s + 1 : *rom ? rom : "RetroArch");
        char *d = strrchr(name, '.');
        if (d && d > name)
            *d = 0;
        return 1;
    }
    int p = scr_owner();
    if (!p)
        return 0;
    char f[64], c[64];
    CAT(f, "/proc/%d/comm", p);
    rd(f, c, sizeof c);
    if (!*c || !strncmp(c, "emulationst", 11) || !strncmp(c, "Xorg", 4) || !strcmp(c, "qp"))
        return 0;
    *pid = p;
    snprintf(name, n, "%s", c);
    return 1;
}

void game_conf(const char *name, char *o, size_t n) {
    char s[100];
    size_t i = 0;
    for (; name[i] && i < 90; i++)
        s[i] = strchr("/\\\n\t=", name[i]) ? '_' : name[i];
    s[i] = 0;
    if (*s == '.')
        *s = '_';
    snprintf(o, n, DIRC "/games/%s.conf", *s ? s : "_");
}

/* one setting: the game's own file when it has one, else the normal one */
static int step_of(const qp_freq *f, long v);

int cfg(const char *key, int none) {
    char b[64], f[400], nm[128];
    int pid, ra;
    static int asked, has;
    static char gf[400];
    if (!asked) {
        asked = 1;
        if (now_playing(nm, sizeof nm, &pid, &ra)) {
            game_conf(nm, gf, sizeof gf);
            has = !access(gf, F_OK);
        }
    }
    CAT(f, "%s", gf);
    if (has && !conf_get(f, key, b, sizeof b))
        return atoi(b);
    if (!conf_get(CONF, key, b, sizeof b))
        return atoi(b);
    return none;
}

/* before 2026-12-24 the limit was one of four choices */
void old_rate(const char *file) {
    static const char *const was[] = {"30", "40", "50", "60"};
    char b[8];
    if (conf_get(file, "target", b, sizeof b))
        return;
    int i = atoi(b);
    if (conf_get(file, "fps", b, sizeof b))
        conf_put(file, "fps", was[i < 0 || i > 3 ? 3 : i]);
    conf_put(file, "target", 0);
}

static int put_cfg(const char *key, const char *val) {
    char nm[128], gf[400];
    int pid, ra;
    if (now_playing(nm, sizeof nm, &pid, &ra)) {
        game_conf(nm, gf, sizeof gf);
        if (!access(gf, F_OK))
            return conf_put(gf, key, val);
    }
    return conf_put(CONF, key, val);
}

static const char *clean(char *s) {
    for (char *q = s; *q; q++)
        if (*q == '\t' || *q == '\n')
            *q = ' ';
    return s;
}

static void spell(char *c) {
    char o[64] = "";
    for (char *p = c; *p && strlen(o) < 56; p++) {
        size_t n = strlen(o);
        if (*p == '+')
            strcat(o, " + ");
        else {
            o[n] = p > c && p[-1] != '+' && *p >= 'A' && *p <= 'Z' ? *p + 32 : *p;
            o[n + 1] = 0;
        }
    }
    strcpy(c, o);
}

static void hm(long min, char *o, size_t n) {
    if (min < 0)
        snprintf(o, n, "…");
    else if (min < 60)
        snprintf(o, n, "%ld min", min);
    else
        snprintf(o, n, "%ld h %02ld m", min / 60, min % 60);
}

static void ago(long t, char *o, size_t n) {
    long d = (time(0) - t) / 60;
    if (t <= 0)
        snprintf(o, n, "never");
    else if (d < 1)
        snprintf(o, n, "just now");
    else if (d < 60)
        snprintf(o, n, "%ld min ago", d);
    else if (d < 2880)
        snprintf(o, n, "%ld h ago", d / 60);
    else
        snprintf(o, n, "%ld days ago", d / 1440);
}

/* --- RetroArch: the core's folder name, and settings kept for one game (used the next time it starts) --- */
static int core_name(const char *so, char *o, size_t n) {
    const char *pat[] = {RA "/cores/%s_libretro.info", HOME "/.config/retroarch32/cores/%s_libretro.info",
                         "/usr/share/libretro/info/%s_libretro.info"};
    for (int i = 0; i < 3; i++) {
        char p[400];
        snprintf(p, sizeof p, pat[i], so);
        if (!ra_cfg(p, "corename", o, n) && *o && plain(o))
            return 0;
    }
    return -1;
}

static int ov_path(char *o, size_t n, char *sys, size_t sn, char *core, size_t cn) {
    int pid;
    char so[96] = "", rom[1024] = "";
    if (!ra_game(&pid, so, sizeof so, rom, sizeof rom) || core_name(so, core, cn))
        return -1;
    char *g = strrchr(rom, '/');
    if (!g)
        return -1;
    *g++ = 0;
    char *s = strrchr(rom, '/');
    snprintf(sys, sn, "%s", s ? s + 1 : rom);
    char *d = strrchr(g, '.');
    if (d)
        *d = 0;
    char link[64], exe[200];
    CAT(link, "/proc/%d/exe", pid);
    ssize_t k = readlink(link, exe, sizeof exe - 1);
    exe[k > 0 ? k : 0] = 0;
    snprintf(o, n, "%s/config/%s/%s.cfg", strstr(exe, "32") ? HOME "/.config/retroarch32" : RA, core, g);
    return 0;
}

static int ov_put(const char *key, const char *val) {
    char p[900], sy[96], co[96], l[512], k[96];
    if (ov_path(p, sizeof p, sy, sizeof sy, co, sizeof co))
        return -1;
    static char b[16384];
    size_t u = 0;
    b[0] = 0;
    FILE *f = fopen(p, "re");
    if (f) {
        while (fgets(l, sizeof l, f))
            if (sscanf(l, "%95s", k) != 1 || strcmp(k, key))
                u += snprintf(b + u, u < sizeof b ? sizeof b - u : 0, "%s", l);
        fclose(f);
    }
    if (u > sizeof b - 300)
        return -1;
    if (val)
        snprintf(b + u, sizeof b - u, "%s = \"%s\"\n", key, val);
    char d[900];
    CAT(d, "%s", p);
    *strrchr(d, '/') = 0;
    if (access(d, F_OK)) {
        if (mkdir(d, 0755))
            return -1;
        if (owner(d)) {
        }
    }
    char t[920];
    CAT(t, "%s.new", p);
    f = fopen(t, "we");
    if (!f)
        return -1;
    fputs(b, f);
    if (fclose(f))
        return -1;
    if (owner(t)) {
    }
    return rename(t, p);
}

static int ov_is(const char *key, const char *val) {
    char p[900], sy[96], co[96], v[64];
    return !ov_path(p, sizeof p, sy, sizeof sy, co, sizeof co) && !ra_cfg(p, key, v, sizeof v) && !strcmp(v, val);
}

/* --- pages --- */
static int silent(int (*f)(qp_hw *, const char *), qp_hw *h, const char *a, const char *key) {
    fflush(stdout);
    int s = dup(1), p[2];
    if (pipe(p))
        return -1;
    dup2(p[1], 1);
    close(p[1]);
    f(h, a);
    fflush(stdout);
    dup2(s, 1);
    close(s);
    char b[512];
    ssize_t n = read(p[0], b, 511);
    close(p[0]);
    b[n > 0 ? n : 0] = 0;
    char *q = strstr(b, key);
    return q ? atoi(q + strlen(key)) : -1;
}

static int bright1(qp_hw *h, const char *a) {
    return bright(h, a);
}

static int volume1(qp_hw *h, const char *a) {
    return volume(h, a);
}

static const char *out_name(const char *p) {
    return !strcasecmp(p, "SPK")      ? "Speaker"
           : !strcasecmp(p, "HP")     ? "Headphones"
           : !strcasecmp(p, "OFF")    ? "Off"
           : !strcasecmp(p, "SPK_HP") ? "Both"
                                      : p;
}

static int wifi_up(qp_hw *h) {
    char p[80], b[24];
    CAT(p, "/sys/class/net/%s/operstate", h->iface);
    rd(p, b, sizeof b);
    return !strcmp(b, "up");
}

static int air(void) {
    glob_t g;
    int n = 0, s = 0;
    if (!glob("/sys/class/rfkill/rfkill*/soft", 0, 0, &g)) {
        for (size_t i = 0; i < g.gl_pathc; i++) {
            n++;
            s += rdl(g.gl_pathv[i], 0) != 0;
        }
        globfree(&g);
    }
    return s == n && (n || radio_was_cut("wlan") || radio_was_cut("bluetooth")); /* one without power is not listed */
}

/* A page can be shown, hidden, or left to what this console has. Looked at each time, so a Wi-Fi or Bluetooth stick
 * that is plugged in later counts too. */
static int any(const char *pattern) {
    glob_t g;
    int yes = !glob(pattern, 0, 0, &g);
    if (yes)
        globfree(&g);
    return yes;
}

static int has_wifi(void) {
    return any("/sys/class/net/*/wireless") || any("/sys/class/net/*/phy80211") || any("/sys/class/net/wlan*") ||
           radio_was_cut("wlan");
}

static int has_bt(void) {
    return any("/sys/class/bluetooth/hci*") || radio_was_cut("bluetooth");
}

static int shown(const char *key, int found) {
    int how = cfg(key, 0);
    return how == 1 || (how != 2 && found);
}

/* the Bluetooth devices that were connected last, newest first: "address<tab>name" */
#define BTLAST "/home/ark/.config/quickpanel/bluetooth"

typedef struct {
    char mac[18], name[72];
} btdev;

static int bt_last(btdev *d, int max) {
    int n = 0;
    FILE *f = fopen(BTLAST, "re");
    char l[120];
    while (f && n < max && fgets(l, sizeof l, f))
        if (sscanf(l, "%17[^\t]\t%71[^\n]", d[n].mac, d[n].name) == 2 && mac_ok(d[n].mac))
            n++;
    if (f)
        fclose(f);
    return n;
}

static void bt_note(const char *mac, const char *name) {
    btdev d[12];
    int n = bt_last(d, 12);
    if (!mac_ok(mac) || !*name || (n && !strcasecmp(d[0].mac, mac)))
        return;
    FILE *f = fopen(BTLAST ".new", "we");
    if (!f)
        return;
    fprintf(f, "%s\t%s\n", mac, name);
    for (int i = 0; i < n; i++)
        if (strcasecmp(d[i].mac, mac))
            fprintf(f, "%s\t%s\n", d[i].mac, d[i].name);
    if (!fclose(f))
        rename(BTLAST ".new", BTLAST);
}

static int bt_devices(const char *which, btdev *d, int max) {
    int n = 0;
    if (run(4, big, sizeof big, "bluetoothctl", "devices", which, NULL))
        return 0;
    for (char *sv, *l = strtok_r(big, "\n", &sv); l && n < max; l = strtok_r(0, "\n", &sv))
        if (sscanf(l, "Device %17s %71[^\n]", d[n].mac, d[n].name) == 2 && mac_ok(d[n].mac)) {
            clean(d[n].name);
            n++;
        }
    return n;
}

static const btdev *bt_find(const btdev *d, int n, const char *mac) {
    for (int i = 0; i < n; i++)
        if (!strcasecmp(d[i].mac, mac))
            return d + i;
    return 0;
}

/* Bluetooth in the quick settings: the switch, the last four devices to connect with one press, and the page for new
 * ones */
#define BT_SHOWN 4

static void bt_rows(void) {
    btdev on[8], paired[24], last[12], show[BT_SHOWN];
    int up = !radio_was_cut("bluetooth") && bt_service() && !run(4, big, sizeof big, "bluetoothctl", "show", NULL) &&
             strstr(big, "Powered: yes");
    printf("W\tbton\tBluetooth\t%d\n", up);
    if (up) {
        int n_on = bt_devices("Connected", on, 8), n_paired = bt_devices("Paired", paired, 24), n = 0;
        for (int i = n_on - 1; i >= 0; i--)
            if (bt_find(paired, n_paired, on[i].mac))
                bt_note(on[i].mac, on[i].name);
        int n_last = bt_last(last, 12);
        for (int i = 0; i < n_last && n < BT_SHOWN; i++) /* one that was removed since is left out */
            if (bt_find(paired, n_paired, last[i].mac))
                show[n++] = last[i];
        for (int i = 0; i < n_paired && n < BT_SHOWN; i++)
            if (!bt_find(show, n, paired[i].mac))
                show[n++] = paired[i];
        for (int i = 0; i < n; i++) {
            int c = bt_find(on, n_on, show[i].mac) != 0;
            printf("A\t%s:%s\t%s\t%s\t\tear\n", c ? "off" : "on", show[i].mac, show[i].name, c ? "Connected" : "");
        }
    }
    puts("G\tquick/bt\tAdd device\t");
}

static void p_quick(qp_hw *h) {
    char s[160] = "", ssid[80] = "";
    int bt = bt_sink(s, sizeof s);
    printf("H\tBrightness\nS\tbright\t\t%d\tsun\nH\tAudio\nS\tvolume\t\t%d\tvol\n",
           silent(bright1, h, 0, "\"percent\":"), silent(volume1, h, 0, "\"percent\":"));
    if (h->n_paths) {
        run(3, big, sizeof big, "amixer", "sget", h->amix_path, NULL);
        char now[24] = "";
        char *q = strstr(big, "Item0: '");
        if (q)
            sscanf(q + 8, "%23[^']", now);
        int k = 0;
        printf("C\tout\t%s\t", bt ? "Console sound" : "Sound goes to");
        for (int i = 0; i < h->n_paths; i++)
            if (!strcmp(now, h->paths[i]))
                k = i;
        printf("%d\t", k);
        for (int i = 0; i < h->n_paths && i < 8; i++)
            printf("%s%s", i ? "," : "", out_name(h->paths[i]));
        printf("\t%s\n", bt ? "The sound is on the earbuds now" : "");
    }
    puts("A\tmute\tMute or unmute\nH\tPower\nG\tquick/power\tShut down or restart");
    int joined;
    wifi_using(ssid, sizeof ssid, &joined);
    int wifi_ = shown("show_wifi", has_wifi()), bt_ = shown("show_bt", has_bt());
    if (wifi_ || bt_)
        printf("H\tConnections\nW\tair\tAirplane mode\t%d\n", air());
    if (wifi_)
        printf("G\tquick/wifi\tWi-Fi\t%s%s\n",
               !*ssid   ? wifi_up(h)       ? "Connected"
                          : radio_on("wlan") ? "Not connected"
                                             : "Off"
               : joined ? ""
                        : "Connecting to ",
               clean(ssid));
    if (bt_)
        bt_rows();
    printf("H\tScreen\nW\tnight\tNight mode\t%d\tWarmer colours, easier on the eyes in the dark\n", cfg("night", 0));
    char c[64];
    if (conf_get(CONF, "combo", c, sizeof c))
        strcpy(c, COMBO);
    spell(c);
    printf("H\tPanel\nG\tquick/keys\tOpen buttons\t%s\nW\tpause\tPause the game behind "
           "it\t%d\nH\tOther\nA\toptions\tConsole settings\t\tOpens the Options list of dArkOS\n",
           c, cfg("pause", 0));
}

static void p_power(void) {
    char nm[128] = "";
    int pid, ra, on = now_playing(nm, sizeof nm, &pid, &ra);
    puts("TITLE\tPower");
    if (on && !ra)
        printf("I\tSave in %s first\t\tIt cannot be saved from here\n", clean(nm));
    printf("A\toff\tShut down\t\t%s\nA\treboot\tRestart\t\t%s\nH\tShort breaks\nA\tsleep\tSleep\nA\tdark\tScreen "
           "off\t\tAny button wakes it\nH\tIf the menu hangs\nA\tes\tRestart the menu\n",
           on && ra ? "The game is saved and closed first" : "", on && ra ? "The game is saved and closed first" : "");
}

static const char *wlan(void);

/* "Remote Services" of dArkOS: reaching the console from a computer. Its unit has another name here and there. */
static const char *ssh_unit(void) {
    return !run(4, 0, 0, "systemctl", "cat", "ssh.service", NULL)    ? "ssh.service"
           : !run(4, 0, 0, "systemctl", "cat", "sshd.service", NULL) ? "sshd.service"
                                                                     : 0;
}

static void my_address(char *o, size_t n) {
    struct ifaddrs *all, *a;
    *o = 0;
    if (getifaddrs(&all))
        return;
    for (a = all; a; a = a->ifa_next)
        if (a->ifa_addr && a->ifa_addr->sa_family == AF_INET && !strcmp(a->ifa_name, wlan()))
            inet_ntop(AF_INET, &((struct sockaddr_in *)a->ifa_addr)->sin_addr, o, n);
    freeifaddrs(all);
}

static void remote_row(void) {
    const char *u = ssh_unit();
    char ip[48];
    if (!u)
        return;
    int on = !run(4, 0, 0, "systemctl", "is-active", "--quiet", u, NULL);
    my_address(ip, sizeof ip);
    printf("W\tremote\tRemote services\t%d\t%s%s\n", on,
           on && *ip ? "From a computer: ssh ark@" : "Reach this console from a computer", on ? ip : "");
}

static int remote_set(int on) {
    const char *u = ssh_unit();
    if (!u || run(20, 0, 0, "systemctl", on ? "enable" : "disable", "--now", u, NULL))
        return fail("Remote services did not answer");
    if (on) /* the first start of all makes the keys the computer knows this console by */
        run(20, 0, 0, "systemctl", "start", u, NULL);
    puts("R");
    return 0;
}

/* --- Wi-Fi: what it may use --- */
static void wifi_power_row(void) {
    static const char *N[] = {"Full strength", "Medium strength", "Low strength"};
    int tx = cfg("wifitx", 0), ps = cfg("wifips", 0);
    printf("G\tquick/wifi/power\tPower saving\t%s\n", tx > 0 && tx < 3 ? N[tx] : ps ? "Sleeps between data" : N[0]);
}

static void p_wifi_power(void) {
    float dbm;
    int sleeps, tx = cfg("wifitx", 0), on = radio_on("wlan");
    wifi_now(on ? wlan() : "", &dbm, &sleeps);
    int ps = cfg("wifips", sleeps > 0);
    printf("TITLE\tWi-Fi power\nH\tWhile it is on\n"
           "C\ttx\tStrength\t%d\tFull,Medium,Low\tLower saves battery. The console has to be nearer to the router\n",
           tx < 0 || tx > 2 ? 0 : tx);
    printf("W\tps\tSleep between data\t%d\tSaves battery. Streaming and online play can stutter\n", ps);
    puts("H\tTurn it off");
    printf("W\tidle\tWhen not used\t%d\tAfter 5 minutes without a connection\n"
           "W\tgame\tWhile you play\t%d\tRetroArch games. It comes back when you close the game\n",
           cfg("wifiidle", 1), cfg("wifigame", 0));
    if (!on)
        return;
    puts("H\tNow");
    if (dbm < 0 && sleeps < 0) {
        puts("I\tThis console can't change it\t\tThe program \"iw\" is missing, or the Wi-Fi chip does not answer");
        return;
    }
    int off = tx > 0 && tx < 3 && dbm >= 0 && fabsf(dbm - WIFI_MBM[tx] / 100.f) > 1.5f;
    if (dbm >= 0)
        printf("I\tStrength\t%.0f dBm\t%s\n", dbm, off ? "This Wi-Fi chip keeps its own strength" : "");
    if (sleeps >= 0)
        printf("I\tSleep between data\t%s\t%s\n", sleeps ? "On" : "Off",
               sleeps != ps ? "This Wi-Fi chip did not take the setting" : "");
}

/* --- Wi-Fi on a console without NetworkManager: wpa_supplicant by itself, which every Linux Wi-Fi is built on --- */
static int has_nm(void) {
    char o[32];
    return !run(4, o, sizeof o, "nmcli", "-t", "-f", "RUNNING", "general", NULL) && !strncmp(o, "running", 7);
}

static int wpa(char *o, size_t n, const char *a, const char *b, const char *c, const char *d) {
    return run(6, o, n, "wpa_cli", "-i", wlan(), a, b, c, d, NULL);
}

/* its lists: a line of titles, then fields with tabs between */
static int cells(char *l, char **f, int n) {
    int c = 0;
    for (char *q = l; q && c < n;) {
        f[c++] = q;
        q = c < n ? strchr(q, '\t') : 0;
        if (q)
            *q++ = 0;
    }
    return c;
}

static void p_wifi_wpa(int scan) {
    static char known[8192], found[16384];
    int on = !radio_was_cut("wlan") && !air();
    printf("TITLE\tWi-Fi\nW\tradio\tWi-Fi\t%d\nW\tidle\tOff when not used\t%d\tAfter 5 minutes without a connection\n",
           on, cfg("wifiidle", 1));
    if (!on)
        return;
    wifi_power_row();
    remote_row();
    if (wpa(known, sizeof known, "list_networks", 0, 0, 0) || strstr(known, "Failed")) {
        puts("I\tWi-Fi did not answer\t\tThis console sets up Wi-Fi in a way the panel does not know");
        return;
    }
    if (scan) {
        wpa(0, 0, "scan", 0, 0, 0);
        sleep(4);
    }
    wpa(found, sizeof found, "scan_results", 0, 0, 0);

    struct {
        char *id, *name;
        int use;
    } kn[48];

    int nk = 0, ns = 0;
    char *seen[40], *s;
    for (char *l = strtok_r(known, "\n", &s); l && nk < 48; l = strtok_r(0, "\n", &s)) {
        char *f[4] = {"", "", "", ""};
        if (*l < '0' || *l > '9' || cells(l, f, 4) < 2)
            continue;
        kn[nk].id = f[0];
        kn[nk].name = f[1];
        kn[nk++].use = strstr(f[3], "CURRENT") != 0;
    }
    puts("H\tNetworks");
    for (char *l = strtok_r(found, "\n", &s); l && ns < 40; l = strtok_r(0, "\n", &s)) {
        char *f[5];
        if (cells(l, f, 5) < 5 || !*f[4] || !strchr(l, ':'))
            continue;
        int again = 0, k = -1;
        for (int i = 0; i < ns; i++)
            again |= !strcmp(seen[i], f[4]);
        if (again)
            continue;
        seen[ns++] = f[4];
        for (int i = 0; i < nk; i++)
            if (!strcmp(kn[i].name, f[4]))
                k = i;
        int dbm = atoi(f[2]), lock = strstr(f[3], "WPA") || strstr(f[3], "WEP") || strstr(f[3], "SAE");
        const char *st = dbm >= -60 ? "Strong" : dbm >= -72 ? "Good" : "Weak";
        if (k >= 0 && kn[k].use)
            printf("A\tdrop:%s\t%s\tConnected\n", kn[k].id, f[4]);
        else if (k >= 0)
            printf("A\tup:%s\t%s\tSaved, %s\n", kn[k].id, f[4], st);
        else
            printf("%c\tnew:%s\t%s\t%s%s\n", lock ? 'K' : 'A', f[4], f[4], lock ? "Password, " : "", st);
    }
    puts("A\tscan\tSearch again");
}

/* waits for the network, then asks for an address with whatever this console has for that */
static int wpa_wait(void) {
    char st[2048];
    puts("B\tConnecting…");
    fflush(stdout);
    for (int i = 0; i < 40; i++) {
        usleep(500000);
        if (!wpa(st, sizeof st, "status", 0, 0, 0) && strstr(st, "wpa_state=COMPLETED")) {
            const char *w = wlan();
            puts("B\tGetting address…");
            fflush(stdout);
            if (run(15, 0, 0, "dhcpcd", "-n", w, NULL) && run(15, 0, 0, "udhcpc", "-q", "-n", "-i", w, NULL))
                run(15, 0, 0, "dhclient", w, NULL);
            return 0;
        }
    }
    return -1;
}

static int set_wifi_wpa(const char *id, const char *v, const char *typed) {
    const char *n = strchr(id, ':');
    n = n ? n + 1 : "";
    if (!strcmp(id, "scan")) {
        puts("PAGE");
        p_wifi_wpa(1);
        return 0;
    }
    if (!strcmp(id, "radio")) {
        plain_out = 2;
        radio("wlan", atoi(v) ? "on" : "off");
        plain_out = 1;
        puts("R");
        return 0;
    }
    if (!strncmp(id, "drop:", 5)) {
        int r = wpa(0, 0, "disconnect", 0, 0, 0);
        puts("R");
        return r ? fail("could not disconnect") : 0;
    }
    if (!strncmp(id, "up:", 3)) {
        if (wpa(0, 0, "select_network", n, 0, 0) || wpa_wait())
            return fail("Could not connect. Is it in range?");
        wpa(0, 0, "enable_network", "all", 0, 0); /* selecting one turns the others off */
        puts("M\tConnected\nR");
        return 0;
    }
    if (strncmp(id, "new:", 4))
        return 1;
    char net[16] = "", q[140];
    if (strchr(n, '"') || strchr(typed, '"') || wpa(net, sizeof net, "add_network", 0, 0, 0) || *net < '0' ||
        *net > '9')
        return fail("Could not add this network");
    net[strcspn(net, "\n")] = 0;
    CAT(q, "\"%s\"", n);
    int bad = wpa(0, 0, "set_network", net, "ssid", q);
    if (*typed) {
        CAT(q, "\"%s\"", typed);
        bad |= wpa(0, 0, "set_network", net, "psk", q);
    } else
        bad |= wpa(0, 0, "set_network", net, "key_mgmt", "NONE");
    if (bad || wpa(0, 0, "select_network", net, 0, 0) || wpa_wait()) {
        wpa(0, 0, "remove_network", net, 0, 0);
        wpa(0, 0, "enable_network", "all", 0, 0);
        return fail("Could not connect. Check the password.");
    }
    wpa(0, 0, "enable_network", "all", 0, 0);
    wpa(0, 0, "save_config", 0, 0, 0);
    printf("M\tConnected to %s\nR\n", n);
    return 0;
}

/* While connected, NetworkManager forgets the other networks after a while: look again when the page was not open lately */
static int wifi_list_old(void) {
    static const char *f = "/run/quickpanel.scan";
    struct stat s;
    int old = stat(f, &s) || time(0) - s.st_mtime > 90 || s.st_mtime > time(0);
    if (old) {
        int d = open(f, O_CREAT | O_WRONLY | O_CLOEXEC, 0644);
        futimens(d, 0);
        close(d);
    }
    return old;
}

static void p_wifi(int scan) {
    if (!has_nm()) {
        p_wifi_wpa(scan);
        return;
    }
    char out[24] = "", now[80];
    static char known[16384];
    int joined;
    run(4, out, sizeof out, "nmcli", "radio", "wifi", NULL);
    int on = !strncmp(out, "enabled", 7);
    printf(
        "TITLE\tWi-Fi\nW\tradio\tWi-Fi\t%d\t%s\nW\tidle\tOff when not used\t%d\tAfter 5 minutes without a connection\n",
        on,
        on                      ? "Off saves battery"
        : radio_was_cut("wlan") ? "The radio has no power now"
                                : "",
        cfg("wifiidle", 1));
    if (!on)
        return;
    wifi_using(now, sizeof now, &joined);
    run(6, known, sizeof known, "nmcli", "-t", "-f", "NAME,TYPE", "connection", "show", NULL);
    char *kn[64];
    int nk = 0;
    for (char *s, *l = strtok_r(known, "\n", &s); l && nk < 64; l = strtok_r(0, "\n", &s)) {
        char *f[3];
        if (fields(l, f, 2) >= 2 && strstr(f[1], "wireless"))
            kn[nk++] = f[0];
    }
    wifi_power_row();
    remote_row();
    puts("H\tNetworks");
    if (run(18, big, sizeof big, "nmcli", "-t", "-f", "IN-USE,SIGNAL,SECURITY,SSID", "device", "wifi", "list",
            "--rescan", scan || wifi_list_old() ? "yes" : "no", NULL)) {
        puts("I\tWi-Fi did not answer");
        return;
    }
    char *seen[40];
    int ns = 0;
    for (char *s, *l = strtok_r(big, "\n", &s); l; l = strtok_r(0, "\n", &s)) {
        char *f[5];
        if (fields(l, f, 4) < 4 || !*f[3] || ns == 40)
            continue;
        int d = 0;
        for (int i = 0; i < ns; i++)
            d |= !strcmp(seen[i], f[3]);
        if (d)
            continue;
        seen[ns++] = f[3];
        clean(f[3]);
        int sv = 0;
        for (int i = 0; i < nk; i++)
            sv |= !strcmp(kn[i], f[3]);
        int lock = *f[2] && strcmp(f[2], "--"), sig = atoi(f[1]);
        const char *st = sig >= 70 ? "Strong" : sig >= 40 ? "Good" : "Weak";
        int mine = *f[0] == '*' || (*now && !strcmp(now, f[3]));
        if (mine && (joined || !*now))
            printf("A\tdrop:%s\t%s\tConnected\n", f[3], f[3]);
        else if (mine)
            printf("A\tup:%s\t%s\tConnecting…\n", f[3], f[3]);
        else if (sv && lock && wifi_refused(f[3]))
            printf("K\tnew:%s\t%s\tNew password\n", f[3], f[3]);
        else if (sv)
            printf("A\tup:%s\t%s\tSaved, %s\n", f[3], f[3], st);
        else
            printf("%c\tnew:%s\t%s\t%s%s\n", lock ? 'K' : 'A', f[3], f[3], lock ? "Password, " : "", st);
    }
    puts("A\tscan\tSearch again");
}

static void p_bt(int scan) {
    char s[160];
    if (!bt_service() && run(4, 0, 0, "systemctl", "cat", "bluetooth", NULL) == 0) {
        puts("TITLE\tBluetooth\nW\tpower\tBluetooth\t0\tTakes a few seconds the first time");
        return;
    }
    if (radio_was_cut("bluetooth")) {
        puts("TITLE\tBluetooth\nW\tpower\tBluetooth\t0\tThe radio has no power now. Turning it on takes a few seconds");
        return;
    }
    if (run(4, big, sizeof big, "bluetoothctl", "show", NULL) || !strstr(big, "Controller")) {
        puts("TITLE\tBluetooth\nI\tNo Bluetooth found\t\tPlug in a Bluetooth stick, or turn Bluetooth on in Options");
        return;
    }
    int on = strstr(big, "Powered: yes") != 0;
    printf("TITLE\tBluetooth\nW\tpower\tBluetooth\t%d\t%s\nW\tidle\tOff when not used\t%d\tAfter 5 minutes without a "
           "connection\n",
           on, on ? "Off saves battery" : "", cfg("btidle", 1));
    if (!on)
        return;
    if (scan)
        run(14, 0, 0, "bluetoothctl", "--timeout", "10", "scan", "on", NULL);
    run(5, big, sizeof big, "bluetoothctl", "devices", NULL);
    static char all[8192];
    CAT(all, "%s", big);
    puts("H\tDevices");
    for (int pass = 0; pass < 2; pass++) {
        static char c[8192];
        CAT(c, "%s", all);
        for (char *sv, *l = strtok_r(c, "\n", &sv); l; l = strtok_r(0, "\n", &sv)) {
            char m[18], nm[80] = "";
            if (sscanf(l, "Device %17s %79[^\n]", m, nm) < 1 || !mac_ok(m))
                continue;
            run(5, big, sizeof big, "bluetoothctl", "info", m, NULL);
            int pr = strstr(big, "Paired: yes") != 0, co = strstr(big, "Connected: yes") != 0;
            if (pr != !pass)
                continue;
            if (!pr && (!scan || (strlen(nm) == 17 && nm[2] == '-')))
                continue;
            int bp = -1;
            char *b = strstr(big, "Battery Percentage: ");
            if (b)
                sscanf(b, "Battery Percentage: 0x%*x (%d)", &bp);
            char v[40] = "Saved";
            if (co) {
                if (bp >= 0)
                    CAT(v, "%d%%", bp);
                else
                    strcpy(v, "Connected");
            } else if (!pr)
                strcpy(v, "New");
            printf("A\t%s:%s\t%s\t%s\n", co ? "off" : pr ? "on" : "pair", m, clean(nm), v);
        }
    }
    puts("A\tscan\tPair new\t\tPut the earbuds in pairing mode first");
    if (bt_sink(s, sizeof s) == 1) {
        int d = cfg("btdelay", 0);
        printf("T\tdelay\tSound delay\t%d\t0,40,80,120,160,200\tMilliseconds, if sound and picture don't match\n", d);
    }
}

static int pow_now(qp_hw *h, long *mw, long *ma_, long *min, char *st, size_t n) {
    char p[220];
    *mw = *ma_ = 0;
    *min = -1;
    *st = 0;
    if (!h->battery[0])
        return -1;
    CAT(p, "%s/status", h->battery);
    rd(p, st, n);
    CAT(p, "%s/capacity", h->battery);
    long c = rdl(p, -1);
    CAT(p, "%s/charge_full", h->battery);
    long full = rdl(p, 0);
    CAT(p, "%s/voltage_now", h->battery);
    long uv = rdl(p, 0);
    CAT(p, "%s/current_now", h->battery);
    long s = 0;
    for (int i = 0; i < 4; i++) {
        s += labs(rdl(p, 0));
        usleep(15000);
    }
    long ma = s / 4000;
    *ma_ = ma;
    *mw = uv / 1000 * ma / 1000;
    int up = !strcmp(st, "Charging");
    if (full > 100000 && ma > 20)
        *min = (long)((up ? 100 - c : c) / 100.0 * (full / 1000.0) / ma * 60);
    return c;
}

static void gpu_steps(qp_hw *h, long *o, int *n) {
    int k = h->gpu.n;
    *n = 0;
    for (int i = k > 6 ? k - 6 : 0; i < k; i++)
        o[(*n)++] = h->gpu.avail[i];
}

/* was the lock (lock.c) loaded into this program when it started? */
static int can_lock(int pid) {
    char p[40], l[400];
    int yes = 0;
    CAT(p, "/proc/%d/maps", pid);
    FILE *f = pid ? fopen(p, "re") : 0;
    if (!f)
        return 0;
    while (!yes && fgets(l, sizeof l, f))
        yes = strstr(l, "/quicklock.so") != 0;
    fclose(f);
    return yes;
}

/* is there a speed the console does not use by itself? */
static int has_more(const qp_freq *f) {
    return f->n_extra || (f->n && f->avail[f->n - 1] > f->max);
}

static long most(const qp_freq *f) {
    long v = f->n ? f->avail[f->n - 1] : 0;
    for (int i = 0; i < f->n_extra; i++)
        if (f->extra[i] > v)
            v = f->extra[i];
    return v;
}

static int has_chip(const char *name) {
    char b[256];
    int f = open("/proc/device-tree/compatible", O_RDONLY | O_CLOEXEC), n = f < 0 ? 0 : read(f, b, sizeof b);
    if (f >= 0)
        close(f);
    for (char *q = b; n > 0 && q < b + n; q += strnlen(q, b + n - q) + 1)
        if (strnlen(q, b + n - q) == strlen(name) && !strncmp(q, name, strlen(name)))
            return 1;
    return 0;
}

/* 0 not on this console, 1 can be added, 2 added and from the next start on, 3 there, 4 gone again (a system update) */
static int extra_state(const qp_hw *h) {
    char note[400] = "", id[64] = "";
    if (h->gpu.n_extra || (h->n_cpu && h->cpu[0].n_extra))
        return 3;
    if (!has_chip("rockchip,rk3326") || access(QPDIR "/speeds.py", F_OK))
        return 0;
    if (rd(NOTE_SPEEDS, note, sizeof note) < 1)
        return cfg("tryspeeds", 0) != 0; /* not offered yet: it was never tried on a console. tryspeeds=1 shows it */
    rd("/proc/sys/kernel/random/boot_id", id, sizeof id);
    id[strcspn(id, "\n")] = 0;
    return *id && strstr(note, id) ? 2 : 4;
}

static void p_extra(const qp_hw *h) {
    int s = extra_state(h);
    puts("TITLE\tExtra speeds");
    if (s == 2)
        puts("I\tAdded\t\tThey are there after a restart. Then turn on Overclock\nA\trestart\tRestart now");
    else if (s == 3)
        puts("I\tAdded\t\tOverclock on the page before turns them on and off");
    else if (s == 4)
        puts("I\tNot active\t\tA system update may have replaced the startup file\nA\tadd\tAdd them again");
    else
        puts("I\tWhat it does\t\tAdds a few higher speeds, about 6 to 15% faster\n"
             "I\tThe risk\t\tIt changes a startup file on the SD card. If the console then does not start, you need a "
             "computer to put the old file back. A note on the card says how\n"
             "I\tNot for every console\t\tSome chips can't take it: games may close or the console may hang. After a "
             "hang, Overclock is off again\n"
             "A\tadd\tAdd extra speeds\t\tSave your game first. Only with a charged battery");
    if (s >= 2)
        puts("H\tGo back\nA\tremove\tPut the old startup file back\t\tFrom the next start");
}

static int set_extra(qp_hw *h, const char *id) {
    char o[300] = "", st[24] = "";
    if (!strcmp(id, "restart")) {
        puts("D\treboot");
        return 0;
    }
    int add = !strcmp(id, "add");
    if (!add && strcmp(id, "remove"))
        return 1;
    if (add && !extra_state(h))
        return 1;
    if (add) { /* the battery must not run out while it writes */
        long mw, ma, min;
        int c = pow_now(h, &mw, &ma, &min, st, sizeof st);
        if (c >= 0 && c < 30 && strcmp(st, "Charging") && strcmp(st, "Full"))
            return fail("Charge the battery to 30% first");
    }
    puts("B\tWriting…");
    fflush(stdout);
    if (!add)
        conf_put(CONF, "over", 0);
    if (run(60, o, sizeof o, "python3", QPDIR "/speeds.py", id, NULL)) {
        o[strcspn(o, "\n")] = 0;
        return fail(*o ? o : "It did not work. Nothing was changed");
    }
    puts(add ? "M\tAdded. Restart the console\nR" : "M\tThe old file is back. Restart the console\nR\nZ\tconf");
    return 0;
}

static void clocks(qp_hw *h, int autop) {
    int over = cfg("over", 0), man = cfg("cpuman", 0);
    power_extras(h, over);
    const qp_freq *f = &h->cpu[0];
    if (!autop && h->n_cpu && f->n > 1) {
        if (!man)
            printf("T\tcpu\tProcessor limit\t%d\tLOW,MID,HIGH,FULL\tLess power, cooler, longer battery\n",
                   cfg("cpu", 3));
        printf("W\tcpuman\tManual CPU clock\t%d\tKeeps the processor at one speed\n", man);
        if (man) {
            int from = f->n > 8 ? f->n - 8 : 0, now = step_of(f, cfg("cpuclk", f->max / 1000) * 1000L);
            printf("C\tcpuclk\tCPU clock\t%d\t", now < from ? 0 : now - from);
            for (int i = from; i < f->n; i++)
                printf("%s%ld MHz", i > from ? "," : "", f->avail[i] / 1000);
            puts("");
        }
    }
    if (has_more(f) || has_more(&h->gpu) || over) {
        char more[80] = "";
        if (has_more(f))
            CAT(more, "Processor up to %ld MHz. ", most(f) / 1000);
        if (has_more(&h->gpu))
            snprintf(more + strlen(more), sizeof more - strlen(more), "Graphics up to %ld MHz. ",
                     most(&h->gpu) / 1000000);
        printf("W\tover\tOverclock\t%d\t%sHotter, and the battery empties faster\n", over, more);
    }
    static const char *const X[] = {"", "Off", "After a restart", "Added", "Not active"};
    int x = extra_state(h);
    if (x)
        printf("G\tperf/extra\tExtra speeds\t%s\n", X[x]);
}

static void p_perf(qp_hw *h) {
    power_remember(h); /* what the console had before anything here changed it */
    long mw, ma, min;
    char st[24], t[32], nm[128] = "", gf[400];
    int pid, ra;
    int c = pow_now(h, &mw, &ma, &min, st, sizeof st);
    hm(min, t, sizeof t);
    int play = now_playing(nm, sizeof nm, &pid, &ra);
    game_conf(nm, gf, sizeof gf);
    int own = play && !access(gf, F_OK);
    int up = !strcmp(st, "Charging");
    if (c >= 0)
        printf("H\tBattery\nI\t%d%%\t%s%s\t%s %ld.%02ld W\n", c, !strcmp(st, "Full") ? "Full" : t,
               !strcmp(st, "Full") ? ""
               : up                ? " to full"
                                   : " left",
               up ? "Charging with" : "Using", mw / 1000, mw % 1000 / 10);
    if (c >= 0)
        puts("G\tperf/battery\tBattery use of your games\t");
    printf("H\tPerformance settings\n");
    if (play)
        printf("W\tprofile\tUse per-game profile\t%d\t%s: %s\n", own, own ? "Only for" : "Now for every game, playing",
               clean(nm));
    printf("T\thud\tPerformance overlay\t%d\tOFF,FPS,MORE,ALL\n", cfg("hud", 0));
    int autop = cfg("auto", 0), locked = cfg("lock", autop);
    old_rate(own ? gf : CONF);
    int fps = cfg("fps", 60), on = 0;
    if (play && ra)
        puts("I\tFrame limit\tNot for emulators\tFewer pictures would run the game in slow motion. Auto power still "
             "saves battery here");
    else {
        printf("T\tfps\tFrame limit\t%d\t", (fps < FPS_MIN ? 0 : fps > 60 ? 60 - FPS_MIN : fps - FPS_MIN) / 5);
        for (int i = FPS_MIN; i <= 60; i += 5)
            printf("%s%d", i > FPS_MIN ? "," : "", i);
        printf("\nW\tnolimit\tDisable frame limit\t%d\n", !locked);
    }
    if (play && ra)
        printf("W\ttear\tDisable V-sync\t%d\tFaster response, the picture may split. From the next start\n",
               ov_is("video_vsync", "false"));
    else
        printf("W\ttear\tDisable V-sync\t%d\tFaster response, the picture may split\n", cfg("tear", 0));
    printf("W\tauto\tAuto power\t%d\tHolds %s with the lowest processor and graphics speed\n", autop,
           locked ? "the frame limit" : "the game's full speed");
    int tdp = cfg("tdp", 0);
    printf("W\ttdp\tPower limit\t%d\tLowers the speeds until the whole console uses less than this\n", tdp);
    if (tdp) {
        printf("T\ttdpw\tWatts\t%d\t" TDP_NAMES "\n", cfg("tdpw", 3));
        if (up)
            puts("I\tWaits for the battery\t\tThe use cannot be measured while it charges");
    }
    if (locked) {
        if (play && !ra && !can_lock(on = scr_owner()) && on)
            puts("I\tFrom the next start\t\tThis game was started before the lock was there");
    }
    clocks(h, autop);
    if (h->gpu.n > 1 && !autop) {
        long s[6];
        int n;
        gpu_steps(h, s, &n);
        int m = cfg("gpuman", 0);
        printf("W\tgpuman\tManual GPU clock\t%d\tKeeps the graphics chip at one speed\n", m);
        if (m) {
            int k = cfg("gpu", n - 1);
            printf("C\tgpu\tGPU clock\t%d\t", k < n ? k : n - 1);
            for (int i = 0; i < n; i++)
                printf("%s%ld MHz", i ? "," : "", s[i] / 1000000);
            puts("");
        }
    }
    if (play && ra) {
        int sc = ov_is("video_scale_integer", "true") ? 2
                 : ov_is("video_smooth", "true")      ? 0
                 : ov_is("video_smooth", "false")     ? 1
                                                      : 0;
        printf("H\tPicture of this game\nT\tscale\tScaling filter\t%d\tLINEAR,NEAREST,INTEGER\tFrom the next start of "
               "the game\nT\tshape\tScaling mode\t%d\tORIGINAL,FULL SCREEN\tFrom the next start of the game\n",
               sc, ov_is("aspect_ratio_index", "24"));
    }
    puts("H\tEverything\nA\treset\tReset to default");
}

#include "clip.h"
#include "more.c"

static void clip_rows(void) {
    if (!access(CLIP_NOT, F_OK))
        return;
    int on = cfg("clip", 0);
    printf("H\tClip\nW\tclip\tKeep the last 30 seconds\t%d\tTo save a good moment. Uses a little battery\n", on);
    if (on)
        puts("A\tclipsave\tSave the last 30 seconds\t\tWithout sound, in the folder clips");
}

static void p_game(qp_hw *h) {
    char nm[128];
    int pid, ra;
    if (!now_playing(nm, sizeof nm, &pid, &ra)) {
        puts("I\tNo game is running\t\tStart one, then open this panel over it");
        return;
    }
    printf("H\t%s\n", clean(nm));
    if (!ra) {
        puts("I\tThis is not a RetroArch game\t\tSave inside the game itself first\nA\tkill\tClose this program");
        clip_rows();
        return;
    }
    int hk = ra_code(h, "input_enable_hotkey_btn");
    static const char *r[][4] = {{"input_save_state_btn", "save", "Save state", ""},
                                 {"input_load_state_btn", "load", "Load state", ""},
                                 {"input_state_slot_increase_btn", "slot+", "Next save slot", ""},
                                 {"input_state_slot_decrease_btn", "slot-", "Previous save slot", ""},
                                 {"input_toggle_fast_forward_btn", "fast", "Fast forward", "On or off"},
                                 {"input_screenshot_btn", "screenshot", "Screenshot", ""},
                                 {"input_menu_toggle_btn", "menu", "RetroArch menu", ""}};
    int any = 0;
    if (hk && ra_code(h, r[0][0]) && ra_code(h, r[1][0]))
        puts("G\tgame/saves\tSave states\t");
    for (int i = 0; i < 7; i++)
        if (hk && ra_code(h, r[i][0])) {
            any = 1;
            printf("A\t%s\t%s\t%s\n", r[i][1], r[i][2], r[i][3]);
        }
    if (!any)
        puts("I\tNo RetroArch shortcuts are set\t\tSet hotkeys in RetroArch to use them here");
    char p[900], sy[96], co[96];
    if (!ov_path(p, sizeof p, sy, sizeof sy, co, sizeof co)) {
        glob_t g;
        char cur[96] = "", f[400], b[256];
        CAT(f, RA "/config/%s/%s.glslp", co, sy);
        if (!rd(f, b, sizeof b) || *b) {
            char *q = strrchr(b, '/');
            CAT(cur, "%s", q ? q + 1 : b);
            char *d = strstr(cur, ".glslp");
            if (d)
                *d = 0;
        }
        if (!glob(RA "/shaders/*.glslp", 0, 0, &g)) {
            printf("H\tPicture\nG\tgame/shader\tShader for %s\t%s\n", sy, *cur ? cur : "Off");
            globfree(&g);
        }
    }
    clip_rows();
    if (hk && ra_code(h, "input_exit_emulator_btn"))
        puts("H\tDone\nA\tquit\tSave and quit game\t\tMakes a save state first");
}

static void p_shader(void) {
    char p[900], sy[96], co[96], f[400], b[256], cur[96] = "";
    puts("TITLE\tShader");
    if (ov_path(p, sizeof p, sy, sizeof sy, co, sizeof co)) {
        puts("I\tNo RetroArch game is running");
        return;
    }
    CAT(f, RA "/config/%s/%s.glslp", co, sy);
    rd(f, b, sizeof b);
    char *q = strrchr(b, '/');
    CAT(cur, "%s", q ? q + 1 : "");
    char *d = strstr(cur, ".glslp");
    if (d)
        *d = 0;
    printf("I\tFor every %s game\t\tUsed the next time a game starts\nA\ts:off\tOff\t%s\n", sy, *cur ? "" : "✓");
    glob_t g;
    if (!glob(RA "/shaders/*.glslp", 0, 0, &g)) {
        for (size_t i = 0; i < g.gl_pathc && i < 80; i++) {
            char s[96];
            CAT(s, "%s", strrchr(g.gl_pathv[i], '/') + 1);
            s[strlen(s) - 6] = 0;
            printf("A\ts:%s\t%s\t%s\n", s, s, strcmp(s, cur) ? "" : "✓");
        }
        globfree(&g);
    }
}

static void p_bell(void) {
    FILE *f = fopen(NOTES, "re");
    char l[60][400];
    int n = 0;
    while (f && fgets(l[n % 60], 400, f))
        n++;
    if (f)
        fclose(f);
    int a = n > 60 ? n - 60 : 0;
    if (n == a) {
        puts("I\tNothing new");
        return;
    }
    for (int i = n - 1; i >= a; i--) {
        char *s = l[i % 60], w[32];
        s[strcspn(s, "\n")] = 0;
        char *t = strchr(s, '\t');
        if (!t)
            continue;
        *t++ = 0;
        char *u = strchr(t, '\t');
        if (u)
            *u++ = 0;
        ago(atol(s), w, sizeof w);
        printf("I\t%s\t%s\t%s\n", t, w, u ? u : "");
    }
    puts("A\tclear\tClear all");
}

static void p_help(qp_hw *h) {
    char c[64], b[64];
    if (conf_get(CONF, "combo", c, sizeof c))
        strcpy(c, COMBO);
    spell(c);
    printf("H\tThis panel\nI\tOpen\tHold %s\nI\tMove\tD-pad or stick\tHold it to go faster, on sliders too\nI\tChange "
           "page\tLeft, then up or down\tL1 and R1, or L2 and R2, do it as well\nI\tBack\tB\n",
           c);
    puts("H\tIn a RetroArch game");
    static const char *r[][2] = {{"input_save_state_btn", "Save state"},
                                 {"input_load_state_btn", "Load state"},
                                 {"input_toggle_fast_forward_btn", "Fast forward"},
                                 {"input_screenshot_btn", "Screenshot"},
                                 {"input_menu_toggle_btn", "RetroArch menu"},
                                 {"input_exit_emulator_btn", "Quit game"}};
    int hk = ra_code(h, "input_enable_hotkey_btn");
    const char *hn = "?";
    for (int i = 0; i < QB_N; i++)
        if (hk && h->code[i] == hk)
            hn = qb_name[i];
    for (int i = 0; i < 6; i++) {
        int k = ra_code(h, r[i][0]);
        const char *kn = 0;
        for (int j = 0; j < QB_N; j++)
            if (k && h->code[j] == k)
                kn = qb_name[j];
        if (hk && kn)
            printf("I\t%s\t%s %s\n", r[i][1], hn, kn);
    }
    puts("H\tThis console");
    struct ifaddrs *a, *i;
    if (!getifaddrs(&a)) {
        for (i = a; i; i = i->ifa_next)
            if (i->ifa_addr && i->ifa_addr->sa_family == AF_INET && strcmp(i->ifa_name, "lo")) {
                inet_ntop(AF_INET, &((struct sockaddr_in *)i->ifa_addr)->sin_addr, b, sizeof b);
                printf("I\tAddress\t%s\n", b);
            }
        freeifaddrs(a);
    }
    printf("I\tModel\t%s\n", *h->device ? h->device : h->dtname);
    struct statvfs s;
    const char *d[] = {"/roms", "/roms2"};
    for (int k = 0; k < 2; k++)
        if (!statvfs(d[k], &s) && s.f_blocks)
            printf("I\tFree on %s\t%.1f GB\n", d[k] + 1, (double)s.f_bavail * s.f_frsize / 1e9);
    long up = 0;
    rd("/proc/uptime", b, sizeof b);
    up = atol(b) / 60;
    hm(up, b, sizeof b);
    printf("I\tOn for\t%s\n", b);
}

static void p_keys(void) {
    char c[64];
    if (conf_get(CONF, "combo", c, sizeof c))
        strcpy(c, COMBO);
    spell(c);
    printf("TITLE\tOpen buttons\nA\tcapture\tSet new buttons\t%s\tThen hold 1 to 3 buttons together\nT\thold\tHow "
           "long\t%d\tPRESS,0.2 s,0.4 s,0.6 s\tOne button alone always needs 0.4 s\nA\tdefault\tBack to Start + X\n",
           c, cfg("hold", 0));
}

static int connected(void);

/* --- the panel's own settings. The look is shared with the Homelab Retro app: both read and write the same file. ---
 */
static const char *const THEME[] = {"steam", "orbit", "copper", "aurora", "forest", "sunset", "arcade", "tonal"};
#define THEMES ((int)(sizeof THEME / sizeof *THEME))

static void p_set(qp_hw *h) {
    char th[24], c[64];
    int k = 0;
    conf_get(CONF, "theme", th, sizeof th);
    for (int i = 0; i < THEMES; i++)
        if (!strcmp(th, THEME[i]))
            k = i;
    home_row();
    printf("H\tLook\nC\ttheme\tTheme\t%d\tSteam,Orbit,Copper,Aurora,Forest,Sunset,Arcade,Calm blue\n"
           "C\taccent\tHighlight colour\t%d\tFrom the theme,Blue,Orange,Green,Red,Purple,Pink\n"
           "T\ttext\tSize\t%d\tNORMAL,LARGE,LARGER\n",
           k, cfg("accent", 0), cfg("text", 0));
    int app = any("/roms/homelab-retro/retro-gui.py") || any("/roms2/homelab-retro/retro-gui.py") ||
              any(HOME "/homelab-retro/retro-gui.py");
    if (app)
        printf("W\tsame\tSame look in Homelab Retro\t%d\tA change here or there changes both\n", cfg("same", 1));
    int home = connected() || !access(SERVER, F_OK), w = has_wifi(), b = has_bt();
    printf("H\tPages\nC\tshow_home\tHomelab\t%d\tAutomatic,Show,Hide\t%s\nC\tshow_wifi\tWi-Fi\t%d\tAutomatic,Show,"
           "Hide\t%s\n"
           "C\tshow_bt\tBluetooth\t%d\tAutomatic,Show,Hide\t%s\n",
           cfg("show_home", 0), home ? "A Homelab was found" : "No Homelab was found", cfg("show_wifi", 0),
           w ? "This console has Wi-Fi" : "No Wi-Fi was found", cfg("show_bt", 0),
           b ? "This console has Bluetooth" : "No Bluetooth was found");
    if (conf_get(CONF, "combo", c, sizeof c))
        strcpy(c, COMBO);
    spell(c);
    static const char *const way[] = {"upright", "turned right", "upside down", "turned left"};
    char dev[140];
    CAT(dev, "%s, screen %s", *h->dtname ? h->dtname : "Unknown model", way[h->rotate & 3]);
    printf(
        "H\tSound\nW\tvolmem\tOwn volume for each output\t%d\tSpeaker, headphones and every pair of earbuds\n"
        "H\tThis console\nI\t%s\t\t%s\nC\tturn\tTurn the screen\t%d\tAutomatic,No,Right,Upside down,Left\t"
        "Only if the panel lies on its side\nW\tswap\tSwap A and B\t%d\tAlso X and Y. If the buttons are the wrong way "
        "round\nG\tset/keys\tOpen buttons\t%s\nG\tset/update\tUpdates\nH\tEverything\nA\treset\tReset these settings\n",
        cfg("volmem", 1), *h->device ? h->device : "Found by itself", clean(dev), cfg("turn", 0), cfg("swap", 0), c);
}

static int set_set(const char *id, const char *v) {
    static const char *const mine[] = {"theme",     "accent",  "text", "same", "show_home",
                                       "show_wifi", "show_bt", "turn", "swap", "volmem", 0};
    int n = atoi(v);
    if (!strncmp(id, "home:", 5))
        return home_set(strcmp(id + 5, "remove") ? "install" : "remove");
    if (!strcmp(id, "reset")) {
        for (int i = 0; mine[i]; i++)
            conf_put(CONF, mine[i], 0);
        puts("M\tBack to default\nR\nZ\tconf");
        return 0;
    }
    for (int i = 0; mine[i]; i++)
        if (!strcmp(id, mine[i])) {
            if (!i && (n < 0 || n >= THEMES))
                return 1;
            if (conf_put(CONF, id, i ? v : THEME[n]))
                return fail("could not save this");
            puts("Z\tconf");
            if (!strncmp(id, "show_", 5))
                puts("R");
            return 0;
        }
    return 1;
}

/* plugins: a folder with a file "run" and one line "name<tab>icon<tab>note" in "about" */
static void p_plugins(void) {
    puts("B\tp:store\tPlugin store\tshop");
    glob_t g;
    char off[2048] = "";
    conf_get(CONF, "hidden", off, sizeof off);
    if (!glob(PLUGINS "/*/about", 0, 0, &g)) {
        for (size_t i = 0; i < g.gl_pathc; i++) {
            char b[300], id[64], w[80];
            rd(g.gl_pathv[i], b, sizeof b);
            char *e = strrchr(g.gl_pathv[i], '/');
            *e = 0;
            CAT(id, "%s", strrchr(g.gl_pathv[i], '/') + 1);
            char *d = id;
            while (*d >= '0' && *d <= '9')
                d++;
            if (*d == '-')
                d++;
            else
                d = id;
            (void)d;
            CAT(w, ",%s,", id);
            if (*id == '_' || strstr(id, "store") || strstr(off, w))
                continue;
            char *n = strchr(b, '\t');
            if (n)
                *n++ = 0;
            char *k = n ? strchr(n, '\t') : 0;
            if (k)
                *k = 0;
            printf("B\tp:%s\t%s\t%s\n", id, b, n && *n ? n : "plug");
        }
        globfree(&g);
    }
}

/* --- is there a Homelab? Connected before = always; else one is looked for on the home network when the panel opens
 * --- */
static int connected(void) {
    static const char *d[] = {"/roms/homelab-retro", "/roms2/homelab-retro", HOME "/homelab-retro"};
    static char b[1048576];
    for (int i = 0; i < 3; i++) {
        char p[100];
        CAT(p, "%s/retro-sync-state.json", d[i]);
        FILE *f = fopen(p, "re");
        if (!f)
            continue;
        b[fread(b, 1, sizeof b - 1, f)] = 0;
        fclose(f);
        char *s = strstr(b, "\"token\"");
        if (s && (s = strchr(s + 7, '"')) && s[1] && s[1] != '"')
            return 1;
    }
    return 0;
}

/* one server's answer to /lan/hello; anything that is not a Homelab says something else */
static int is_homelab(int fd, uint32_t ip, char *name, size_t n) {
    char b[1024];
    struct in_addr a = {htonl(ip)};
    struct timeval tv = {1, 0};
    fcntl(fd, F_SETFL, 0);
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    CAT(b, "GET /lan/hello HTTP/1.0\r\nHost: %s:8791\r\n\r\n", inet_ntoa(a));
    if (send(fd, b, strlen(b), MSG_NOSIGNAL) < 0)
        return 0;
    size_t u = 0;
    ssize_t r;
    while (u < sizeof b - 1 && (r = recv(fd, b + u, sizeof b - 1 - u, 0)) > 0)
        u += r;
    b[u] = 0;
    if (!strstr(b, "\"homelab-watch\""))
        return 0;
    char *s = strstr(b, "\"name\"");
    s = s ? strchr(s + 6, '"') : 0;
    snprintf(name, n, "%.*s", s ? (int)strcspn(s + 1, "\"") : 7, s ? s + 1 : "Homelab");
    clean(name);
    return 1;
}

static void find_server(void) {
    struct ifaddrs *all, *i;
    int found = 0;
    if (getifaddrs(&all))
        return;
    for (i = all; i && !found; i = i->ifa_next) {
        if (!i->ifa_addr || i->ifa_addr->sa_family != AF_INET || !(i->ifa_flags & IFF_UP) ||
            i->ifa_flags & (IFF_LOOPBACK | IFF_POINTOPOINT))
            continue;
        uint32_t me = ntohl(((struct sockaddr_in *)i->ifa_addr)->sin_addr.s_addr);
        if (me >> 24 != 10 && me >> 20 != 0xac1 && me >> 16 != 0xc0a8)
            continue; /* home networks only */
        struct pollfd f[254];
        for (int k = 0; k < 254; k++) {
            struct sockaddr_in to = {
                .sin_family = AF_INET, .sin_port = htons(8791), .sin_addr.s_addr = htonl((me & ~255u) | (k + 1))};
            f[k] = (struct pollfd){socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0), POLLOUT, 0};
            if (f[k].fd >= 0 && connect(f[k].fd, (void *)&to, sizeof to) && errno != EINPROGRESS) {
                close(f[k].fd);
                f[k].fd = -1;
            }
        }
        for (int64_t end = now_us() + 1500000; !found && now_us() < end;) {
            if (poll(f, 254, 100) <= 0)
                continue;
            for (int k = 0; k < 254 && !found; k++) {
                if (f[k].fd < 0 || !f[k].revents)
                    continue;
                int e = 0;
                socklen_t l = sizeof e;
                char nm[64];
                getsockopt(f[k].fd, SOL_SOCKET, SO_ERROR, &e, &l);
                uint32_t ip = (me & ~255u) | (k + 1);
                if (!e && is_homelab(f[k].fd, ip, nm, sizeof nm)) {
                    struct in_addr a = {htonl(ip)};
                    unlink(SERVER);
                    int o = open(SERVER, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0644);
                    if (o >= 0) {
                        dprintf(o, "http://%s:8791\t%s\n", inet_ntoa(a), nm);
                        close(o);
                    }
                    found = 1;
                }
                close(f[k].fd);
                f[k].fd = -1;
            }
        }
        for (int k = 0; k < 254; k++)
            if (f[k].fd >= 0)
                close(f[k].fd);
    }
    freeifaddrs(all);
    if (!found)
        unlink(SERVER);
}

static void p_status(qp_hw *h) {
    char s[160], p[220], st[24];
    CAT(p, "%s/capacity", h->battery);
    long c = h->battery[0] ? rdl(p, -1) : -1;
    CAT(p, "%s/status", h->battery);
    rd(p, st, sizeof st);
    struct stat a, b;
    int news = !stat(NOTES, &a) && a.st_size > 0 && (stat(NOTES ".seen", &b) || a.st_mtime > b.st_mtime);
    printf("ST\t%ld\t%d\t%d\t%d\t%d\t%d\n", c, !strcmp(st, "Charging"), bt_sink(s, sizeof s), wifi_up(h), news,
           cfg("show_home", 0) == 2   ? 0
           : connected()              ? 2
           : cfg("show_home", 0) == 1 ? 1
                                      : !access(SERVER, F_OK));
}

static int page_main(qp_hw *h, const char *id) {
    plain_out = 1;
    if (!strcmp(id, "quick"))
        p_quick(h);
    else if (!strcmp(id, "quick/wifi/power"))
        p_wifi_power();
    else if (!strcmp(id, "quick/wifi"))
        p_wifi(0);
    else if (!strcmp(id, "quick/bt"))
        p_bt(0);
    else if (!strcmp(id, "quick/keys") || !strcmp(id, "set/keys"))
        p_keys();
    else if (!strcmp(id, "set"))
        p_set(h);
    else if (!strcmp(id, "quick/power"))
        p_power();
    else if (!strcmp(id, "perf"))
        p_perf(h);
    else if (!strcmp(id, "game"))
        p_game(h);
    else if (!strcmp(id, "game/shader"))
        p_shader();
    else if (!strcmp(id, "game/saves"))
        p_saves();
    else if (!strcmp(id, "perf/battery"))
        p_battery(h);
    else if (!strcmp(id, "perf/extra"))
        p_extra(h);
    else if (!strcmp(id, "set/update"))
        p_update();
    else if (!strcmp(id, "bell")) {
        p_bell();
        int f = open(NOTES ".seen", O_CREAT | O_WRONLY | O_NOFOLLOW, 0644);
        if (f >= 0) {
            futimens(f, 0);
            close(f);
        }
    } else if (!strcmp(id, "help"))
        p_help(h);
    else if (!strcmp(id, "plugins"))
        p_plugins();
    else if (!strcmp(id, "status"))
        p_status(h);
    else if (!strcmp(id, "find"))
        find_server();
    else
        return fail("no such page");
    return 0;
}

/* --- changes --- */
static int esapi(const char *path) {
    struct sockaddr_in a = {.sin_family = AF_INET, .sin_port = htons(1234)};
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int s = socket(AF_INET, SOCK_STREAM, 0);
    struct timeval tv = {2, 0};
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    if (connect(s, (void *)&a, sizeof a)) {
        close(s);
        return -1;
    }
    char b[600];
    CAT(b, "POST /launch HTTP/1.0\r\nHost: 127.0.0.1\r\nContent-Length: %zu\r\n\r\n%s", strlen(path), path);
    ssize_t n = write(s, b, strlen(b));
    n = read(s, b, sizeof b - 1);
    close(s);
    b[n > 0 ? n : 0] = 0;
    return strstr(b, " 200") ? 0 : -1;
}

static int bt_delay(int step) {
    char port[80] = "", card[80] = "", v[24];
    run(4, big, sizeof big, "pactl", PA, "list", "cards", NULL);
    char *c = strstr(big, "Name: bluez_card");
    if (!c)
        return fail("no earbuds are connected");
    sscanf(c, "Name: %79s", card);
    char *p = strstr(c, "Ports:");
    if (p) {
        p = strchr(p, '\n');
        if (p)
            sscanf(p, " %79[^:]", port);
    }
    if (!*port)
        return fail("these earbuds don't allow it");
    CAT(v, "%d", step * 40000);
    return run(4, 0, 0, "pactl", PA, "set-port-latency-offset", card, port, v, NULL)
               ? fail("these earbuds don't allow it")
               : 0;
}

static int set_bt(const char *id, const char *v);

static int set_quick(qp_hw *h, const char *id, const char *v) {
    int on = atoi(v);
    if (!strcmp(id, "bright"))
        return bright(h, v);
    if (!strcmp(id, "volume"))
        return volume(h, v);
    if (!strcmp(id, "out")) {
        if (on < 0 || on >= h->n_paths)
            return 1;
        return output(h, h->paths[on]);
    }
    if (!strcmp(id, "mute")) {
        int r = mute(h);
        puts("R");
        return r;
    }
    if (!strcmp(id, "reconnect")) {
        char *a[] = {"reconnect"};
        if (bt(1, a))
            return 1;
        puts("M\tThe earbuds are connected\nR");
        return 0;
    }
    if (!strcmp(id, "air")) {
        plain_out = 2; /* these say nothing */
        radio("wlan", on ? "off" : "on");
        radio("bluetooth", on ? "off" : "on");
        plain_out = 1;
        if (!on)
            run(5, 0, 0, "bluetoothctl", "power", "on", NULL);
        puts(on ? "M\tWi-Fi and Bluetooth are off\nR" : "M\tWi-Fi and Bluetooth are on again\nR");
        return 0;
    }
    if (!strcmp(id, "bton"))
        return set_bt("power", v);
    if (!strncmp(id, "on:", 3) || !strncmp(id, "off:", 4))
        return set_bt(id, v);
    if (!strcmp(id, "night")) {
        if (conf_put(CONF, "night", v))
            return fail("could not save this");
        puts("Z\tconf");
        return 0;
    }
    if (!strcmp(id, "pause"))
        return conf_put(CONF, "pause", v);
    if (!strcmp(id, "sleep") || !strcmp(id, "dark")) {
        printf("Z\t%s\n", id);
        return 0;
    }
    if (!strcmp(id, "es")) {
        char nm[128];
        int pid, ra;
        if (now_playing(nm, sizeof nm, &pid, &ra))
            return fail("Close the game first");
        puts("Z\tes");
        return 0;
    }
    if (!strcmp(id, "options")) {
        char nm[128];
        int pid, ra;
        if (now_playing(nm, sizeof nm, &pid, &ra))
            return fail("Close the game first: settings open from the menu");
        puts("P\tp:_options");
        return 0;
    }
    return 1;
}

static int set_wifi(const char *id, const char *v, const char *typed) {
    if (!strcmp(id, "idle"))
        return conf_put(CONF, "wifiidle", v);
    if (!strcmp(id, "game"))
        return conf_put(CONF, "wifigame", v);
    if (!strcmp(id, "tx") || !strcmp(id, "ps")) {
        if (conf_put(CONF, *id == 't' ? "wifitx" : "wifips", v))
            return fail("Could not be saved");
        int bad = radio_on("wlan") && wifi_power();
        puts("R");
        return bad ? fail("The Wi-Fi chip did not take it") : 0;
    }
    if (!strcmp(id, "remote"))
        return remote_set(atoi(v));
    if (!has_nm())
        return set_wifi_wpa(id, v, typed);
    const char *n = strchr(id, ':');
    n = n ? n + 1 : "";
    if (!strcmp(id, "scan")) {
        puts("PAGE");
        p_wifi(1);
        return 0;
    }
    if (!strcmp(id, "radio")) {
        radio("wlan", atoi(v) ? "on" : "off");
        if (atoi(v))
            sleep(3);
        puts("R");
        return 0;
    }
    if (!strncmp(id, "drop:", 5)) {
        int r = run(10, 0, 0, "nmcli", "connection", "down", "id", n, NULL);
        puts("R");
        return r ? fail("could not disconnect") : 0;
    }
    if (!strncmp(id, "up:", 3)) {
        char why[120];
        if (wifi_to(n, 0, 0, why, sizeof why)) {
            puts("R");
            return fail(why);
        }
        printf("M\tConnected to %s\nR\n", n);
        return 0;
    }
    if (!strncmp(id, "new:", 4)) {
        char why[120];
        if (wifi_to(n, 1, typed ? typed : "", why, sizeof why)) {
            puts("R");
            return fail(why);
        }
        printf("M\tConnected to %s\nR\n", n);
        return 0;
    }
    return 1;
}

static int set_bt(const char *id, const char *v) {
    if (!strcmp(id, "idle"))
        return conf_put(CONF, "btidle", v);
    const char *m = strchr(id, ':');
    m = m ? m + 1 : "";
    if (!strcmp(id, "scan")) {
        puts("PAGE");
        p_bt(1);
        return 0;
    }
    if (!strcmp(id, "power")) {
        if (atoi(v))
            bt_wake();
        else
            radio("bluetooth", "off");
        if (atoi(v))
            run(5, 0, 0, "bluetoothctl", "power", "on", NULL);
        puts("R");
        return 0;
    }
    if (!strcmp(id, "delay")) {
        if (bt_delay(atoi(v)))
            return 1;
        return conf_put(CONF, "btdelay", v);
    }
    if (!mac_ok(m))
        return 1;
    char *a[2] = {!strncmp(id, "off:", 4) ? "disconnect" : "connect", (char *)m};
    if (!strncmp(id, "pair:", 5)) {
        run(25, big, sizeof big, "bluetoothctl", "--timeout", "20", "pair", m, NULL);
        run(5, 0, 0, "bluetoothctl", "trust", m, NULL);
    }
    if (bt(2, a)) {
        puts("R");
        return 1;
    }
    if (*a[0] == 'c') {
        btdev on[8];
        const btdev *d = bt_find(on, bt_devices("Connected", on, 8), m);
        if (d)
            bt_note(m, d->name);
    }
    {
        char nm[128];
        int pid, ra,
            late = *a[0] != 'd' && now_playing(nm, sizeof nm, &pid, &ra) && access("/run/user/1000/pulse/native", F_OK);
        printf("M\t%s\nR\n", *a[0] == 'd' ? "Disconnected"
                             : late       ? "Connected. This game uses them from its next start."
                                          : "Connected");
    }
    return 0;
}

/* what can be different for one game */
static const char *const per_game[] = {"hud",    "auto",   "lock", "fps",  "cpu", "cpuman", "tear",
                                       "cpuclk", "gpuman", "gpu",  "over", "tdp", "tdpw",   0};

static int set_perf(qp_hw *h, const char *id, const char *v) {
    int on = atoi(v);
    char nm[128], gf[400];
    int pid, ra, play;
    if (!strcmp(id, "profile")) {
        play = now_playing(nm, sizeof nm, &pid, &ra);
        if (!play)
            return fail("no game is running");
        game_conf(nm, gf, sizeof gf);
        if (!on) {
            unlink(gf);
            puts("R\nZ\tconf");
            return 0;
        }
        conf_put(gf, "own", "1");
        for (int i = 0; per_game[i]; i++) {
            char b[64];
            if (!conf_get(CONF, per_game[i], b, sizeof b))
                conf_put(gf, per_game[i], b);
        }
        puts("R\nZ\tconf");
        return 0;
    }
    if (!strcmp(id, "scale")) {
        if (ov_put("video_scale_integer", on == 2 ? "true" : "false") ||
            ov_put("video_smooth", on == 0 ? "true" : "false"))
            return fail("could not save this for the game");
        puts("M\tFrom the next start of this game");
        return 0;
    }
    if (!strcmp(id, "shape")) { /* 22 = as the emulator says, 24 = the whole screen */
        if (ov_put("aspect_ratio_index", on ? "24" : "22"))
            return fail("could not save this for the game");
        puts("M\tFrom the next start of this game");
        return 0;
    }
    if (!strcmp(id, "nolimit")) {
        if (put_cfg("lock", on ? "0" : "1"))
            return fail("could not save this");
        puts("R\nZ\tconf");
        return 0;
    }
    if (!strcmp(id, "fps")) {
        char f[8];
        CAT(f, "%d", FPS_MIN + 5 * (on < 0 ? 0 : on > 10 ? 10 : on));
        int off = !cfg("lock", cfg("auto", 0));
        if (put_cfg("fps", f) || (off && put_cfg("lock", "1"))) /* moving it means you want it */
            return fail("could not save this");
        puts(off ? "R\nZ\tconf" : "Z\tconf");
        return 0;
    }
    if (!strcmp(id, "tear") && now_playing(nm, sizeof nm, &pid, &ra) && ra) {
        if (ov_put("video_vsync", on ? "false" : "true"))
            return fail("could not save this for the game");
        puts("M\tFrom the next start of this game");
        return 0;
    }
    if (!strcmp(id, "reset")) {
        play = now_playing(nm, sizeof nm, &pid, &ra);
        if (play) {
            game_conf(nm, gf, sizeof gf);
            unlink(gf);
        }
        for (int i = 0; per_game[i]; i++)
            conf_put(CONF, per_game[i], 0);
        puts("M\tBack to default\nR\nZ\tconf");
        return 0;
    }
    for (int i = 0; per_game[i]; i++)
        if (!strcmp(id, per_game[i])) {
            char mhz[16];
            if (!strcmp(id, "cpuclk")) { /* kept as a speed, so it still fits when the list changes */
                power_extras(h, cfg("over", 0));
                const qp_freq *f = &h->cpu[0];
                int n = on + (f->n > 8 ? f->n - 8 : 0);
                if (on < 0 || n >= f->n)
                    return 1;
                CAT(mhz, "%ld", f->avail[n] / 1000);
                v = mhz;
            }
            if (put_cfg(id, v))
                return fail("could not save this");
            if (strcmp(id, "hud") && strcmp(id, "tdpw") && strcmp(id, "tear") && strcmp(id, "cpu") &&
                strcmp(id, "gpu") && strcmp(id, "cpuclk"))
                puts("R"); /* other lines belong to it */
            puts("Z\tconf");
            return 0;
        }
    return 1;
}

static int set_game(const char *id, const char *v) {
    char nm[128];
    int pid, ra;
    if (!strcmp(id, "clip")) {
        conf_put(CONF, "clip", v);
        puts("Z\tconf\nR");
        return 0;
    }
    if (!strcmp(id, "clipsave")) {
        long k = rdl(CLIP_PID, 0);
        if (k < 2 || kill(k, SIGUSR2))
            return fail("it starts with the next few seconds of play");
        puts("M\tSaving…");
        return 0;
    }
    if (!now_playing(nm, sizeof nm, &pid, &ra))
        return fail("no game is running");
    if (!strcmp(id, "kill")) {
        if (ra || pid < 2)
            return 1;
        kill(pid, SIGCONT);
        if (kill(pid, SIGTERM))
            return fail("it did not close");
        puts("D\tnothing");
        return 0;
    }
    printf("D\t%s\n", id);
    return 0;
}

static int set_shader(const char *id) {
    char p[900], sy[96], co[96];
    if (strncmp(id, "s:", 2) || ov_path(p, sizeof p, sy, sizeof sy, co, sizeof co))
        return fail("no RetroArch game is running");
    char *a[] = {"set", co, sy, (char *)id + 2};
    if (shader(4, a))
        return 1;
    puts("M\tUsed the next time a game starts\nR");
    return 0;
}

static int set_main(qp_hw *h, const char *pg, const char *id, const char *v) {
    plain_out = 1;
    const char *typed = getenv("QP_VALUE");
    char ty[100] = "";
    if (typed)
        CAT(ty, "%s", typed);
    unsetenv("QP_VALUE");
    if (!strcmp(pg, "quick/power")) {
        if (!strcmp(id, "off") || !strcmp(id, "reboot")) {
            printf("D\t%s\n", id);
            return 0;
        }
        return set_quick(h, id, v);
    }
    if (!strcmp(pg, "quick"))
        return set_quick(h, id, v);
    if (!strcmp(pg, "quick/wifi") || !strcmp(pg, "quick/wifi/power"))
        return set_wifi(id, v, ty);
    if (!strcmp(pg, "quick/bt"))
        return set_bt(id, v);
    if (!strcmp(pg, "perf"))
        return set_perf(h, id, v);
    if (!strcmp(pg, "game"))
        return set_game(id, v);
    if (!strcmp(pg, "game/shader"))
        return set_shader(id);
    if (!strcmp(pg, "game/saves"))
        return set_saves(id, v);
    if (!strcmp(pg, "perf/battery"))
        return set_battery(id, v);
    if (!strcmp(pg, "perf/extra"))
        return set_extra(h, id);
    if (!strcmp(pg, "set/update"))
        return set_update(id, v);
    if (!strcmp(pg, "set"))
        return set_set(id, v);
    if (!strcmp(pg, "quick/keys") || !strcmp(pg, "set/keys")) {
        if (!strcmp(id, "capture")) {
            puts("Z\tcapture");
            return 0;
        }
        if (!strcmp(id, "default"))
            conf_put(CONF, "combo", 0);
        else if (!strcmp(id, "hold"))
            conf_put(CONF, "hold", v);
        puts("R\nZ\tconf");
        return 0;
    }
    if (!strcmp(pg, "bell") && !strcmp(id, "clear")) {
        unlink(NOTES);
        puts("R");
        return 0;
    }
    return 1;
}

static int game_do(qp_hw *h, const char *c) {
    static const char *x[][2] = {{"slot+", "input_state_slot_increase_btn"},
                                 {"slot-", "input_state_slot_decrease_btn"}};
    for (int i = 0; i < 2; i++)
        if (!strcmp(c, x[i][0])) {
            int k[2] = {ra_code(h, "input_enable_hotkey_btn"), ra_code(h, x[i][1])};
            return !k[0] || !k[1] || pad_send(h->pad, k, 2, 120);
        }
    if (!strncmp(c, "load:", 5) || !strncmp(c, "save:", 5))
        return slot_do(h, c);
    if (!strcmp(c, "app"))
        return run(8, 0, 0, "systemd-run", "--collect", "--unit=quickpanel-app", "/bin/bash", QPDIR "/app.sh",
                   NULL);         /* on its own, so a restart of the panel does not end it */
    if (!strncmp(c, "opt:", 4)) { /* a page of the console's own Options, when the menu does not start it for us */
        char full[PATH_MAX], p[300];
        CAT(p, "/opt/system/%s", c + 4);
        if (!realpath(p, full) || strncmp(full, "/opt/system/", 12))
            return 1;
        return run(8, 0, 0, "systemd-run", "--collect", "--unit=quickpanel-options", "/bin/bash", QPDIR "/options.sh",
                   full, NULL);
    }
    if (!strcmp(c, "off") || !strcmp(c, "reboot")) {
        char nm[128];
        int pid, ra;
        if (now_playing(nm, sizeof nm, &pid, &ra) && ra) {
            game_do(h, "quit");
            for (int i = 0; i < 40 && now_playing(nm, sizeof nm, &pid, &ra) && ra; i++)
                usleep(200000);
        }
        sync();
        return run(20, 0, 0, "systemctl", *c == 'o' ? "poweroff" : "reboot", NULL);
    }
    if (!strcmp(c, "quit")) {
        int k[2] = {ra_code(h, "input_enable_hotkey_btn"), ra_code(h, "input_save_state_btn")};
        if (k[0] && k[1]) {
            pad_send(h->pad, k, 2, 120);
            usleep(900000);
        } /* some set-ups ask for quit twice */
        int r = game(h, "quit");
        char nm[128];
        int pid, ra;
        usleep(700000);
        if (now_playing(nm, sizeof nm, &pid, &ra) && ra)
            r = game(h, "quit");
        return r;
    }
    return game(h, c);
}

void note_add(const char *t, const char *d) {
    mkconf();
    FILE *f = fopen(NOTES, "ae");
    if (!f)
        return;
    fprintf(f, "%ld\t%s\t%s\n", (long)time(0), t, d);
    fclose(f);
    if (owner(NOTES)) {
    }
}

/* cap: which step of its speeds the processor may reach (-1 = as set), used by auto power. Nothing is written until a
 * setting asks for it, and "everything normal" is what the console itself had before, not simply the highest speed. */
#define ORIG "/dev/shm/quickpanel.speeds"

void power_remember(qp_hw *h) {
    qp_freq *o[6];
    int n = parts(h, o);
    FILE *f = fopen(ORIG, "re");
    if (f) {
        char d[160];
        long lo, hi;
        while (fscanf(f, "%159s %ld %ld", d, &lo, &hi) == 3)
            for (int i = 0; i < n; i++)
                if (!strcmp(o[i]->dir, d)) {
                    o[i]->min = lo;
                    o[i]->max = hi;
                }
        fclose(f);
        return;
    }
    int fd = open(ORIG, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW, 0600);
    f = fd < 0 ? 0 : fdopen(fd, "w");
    if (!f)
        return;
    for (int i = 0; i < n; i++)
        fprintf(f, "%s %ld %ld\n", o[i]->dir, o[i]->min, o[i]->max);
    fclose(f);
}

void power_extras(qp_hw *h, int over) {
    qp_freq *o[6];
    for (int n = parts(h, o), i = 0; i < n; i++) {
        qp_freq *f = o[i];
        while (f->n && f->n_extra && f->avail[f->n - 1] >= f->extra[0])
            f->n--;
        for (int k = 0; over && k < f->n_extra && f->n < 24; k++)
            f->avail[f->n++] = f->extra[k];
    }
}

/* the kernel's own switch for the processor's extra speeds; it is off when the console starts */
static void boost(const qp_hw *h, int on) {
    static const char *const f = "/sys/devices/system/cpu/cpufreq/boost";
    if (h->n_cpu && h->cpu[0].n_extra && rdl(f, 0) != on)
        wr(f, on ? "1" : "0");
}

/* While the extra speeds are in use a mark lies on the card. Still there from an earlier start? Then the console was not
 * switched off properly, most likely it hung: overclocking goes off, for every game. */
#define FAST DIRC "/fast"

void fast_mark(const qp_hw *h, int on) {
    static int now = -1;
    on = on && (h->gpu.n_extra || (h->n_cpu && h->cpu[0].n_extra));
    if (on == now)
        return;
    now = on;
    if (!on) {
        unlink(FAST);
        return;
    }
    char id[64] = "";
    rd("/proc/sys/kernel/random/boot_id", id, sizeof id);
    int f = open(FAST, O_CREAT | O_WRONLY | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (f < 0)
        return;
    if (write(f, id, strlen(id)) > 0)
        fsync(f);
    close(f);
    sync();
}

int fast_check(void) {
    char was[64] = "", id[64] = "";
    if (rd(FAST, was, sizeof was) < 0)
        return 0;
    rd("/proc/sys/kernel/random/boot_id", id, sizeof id);
    unlink(FAST);
    if (!strcmp(was, id))
        return 0; /* only the panel stopped */
    conf_put(CONF, "over", 0);
    glob_t g;
    if (!glob(DIRC "/games/*.conf", 0, 0, &g)) {
        char b[16];
        for (size_t i = 0; i < g.gl_pathc; i++)
            if (!conf_get(g.gl_pathv[i], "over", b, sizeof b) && atoi(b))
                conf_put(g.gl_pathv[i], "over", "0");
        globfree(&g);
    }
    note_add("Overclock was turned off", "The console was not switched off properly while it was on");
    return 1;
}

static int step_of(const qp_freq *f, long v) {
    int k = 0;
    for (int i = 0; i < f->n; i++)
        if (f->avail[i] <= v)
            k = i;
    return k;
}

/* the highest step a part may use: what the console had by itself, or with overclocking all its kernel knows */
static int top_step(const qp_freq *f, int over) {
    return !f->n ? 0 : over ? f->n - 1 : step_of(f, f->max);
}

void power_tops(const qp_hw *h, int over, int top[QP_PARTS]) {
    top[0] = h->n_cpu ? top_step(&h->cpu[0], over) : 0;
    top[1] = top_step(&h->gpu, over);
    top[2] = top_step(&h->mem, over);
}

static int within(int v, int top) {
    return v < 0 ? 0 : v > top ? top : v;
}

/* cap: for each part the step it may reach (auto power), or NULL = as the player set it */
void power_apply(qp_hw *h, const qp_want *w, const int *cap) {
    static int cpu_on, gpu_on, mem_on;
    int tops[QP_PARTS];
    power_tops(h, w->over, tops);
    int cw = cap || w->cpu < 3 || w->cpuman || w->over;
    int gw = h->gpu.n > 1 && (cap || w->gpuman || w->over), mw = h->mem.n > 1 && cap;
    if (w->over)
        boost(h, 1);
    if (cw || cpu_on)
        for (int i = 0; i < h->n_cpu; i++) {
            qp_freq *f = &h->cpu[i];
            if (!f->n)
                continue;
            int top = top_step(f, w->over);
            int k = w->cpu >= 3 ? top : w->cpu == 2 ? top * 3 / 4 : w->cpu == 1 ? top / 2 : top / 4;
            if (cap)
                k = tops[0] > 0 ? (cap[0] * top + tops[0] / 2) / tops[0]
                                : top; /* a second group of cores follows the first */
            else if (w->cpuman)
                k = step_of(f, w->cpuclk * 1000L);
            k = within(k, w->cpuman && !cap ? f->n - 1 : top);
            long lo = !cw ? f->min : w->cpuman && !cap ? f->avail[k] : f->avail[0];
            limit(f, 1, lo < f->avail[k] ? lo : f->avail[k], f->avail[k]);
        }
    if (gw || gpu_on) {
        qp_freq *f = &h->gpu;
        if (gw && w->gpuman) {
            long s[6];
            int n;
            gpu_steps(h, s, &n);
            int k = w->gpu < 0 || w->gpu >= n ? n - 1 : w->gpu;
            limit(f, 0, s[k], s[k]);
        } else if (gw)
            limit(f, 0, f->avail[0], f->avail[cap ? within(cap[1], tops[1]) : tops[1]]);
        else
            limit(f, 0, f->min, f->max);
    }
    if (mw)
        limit(&h->mem, 0, h->mem.avail[0], h->mem.avail[within(cap[2], tops[2])]);
    else if (mem_on)
        limit(&h->mem, 0, h->mem.min, h->mem.max);
    if (!w->over)
        boost(h, 0);
    cpu_on = cw;
    gpu_on = gw;
    mem_on = mw;
}

/* tells lock.c, inside the running game, how many pictures a second it may show (0 = as many as it likes) */
void lock_set(int fps, int tear) {
    qp_lock l = {LOCK_MAGIC, fps, tear};
    int f = open(LOCK_FILE, O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0644);
    if (f < 0)
        return;
    if (pwrite(f, &l, sizeof l, 0) < 0)
        perror("frame rate lock");
    close(f);
}

/* for the plugins: what is running, the screen's colours, a line of text over the game */
static int playing(void) {
    char nm[128] = "", so[96] = "", rom[1024] = "", co[96] = "", p[900] = "", sy[96] = "", cfgd[300] = "";
    int pid = 0, ra = 0;
    int on = now_playing(nm, sizeof nm, &pid, &ra);
    if (ra) {
        ra_game(&pid, so, sizeof so, rom, sizeof rom);
        if (ov_path(p, sizeof p, sy, sizeof sy, co, sizeof co)) {
            *co = 0;
            char *s = strrchr(rom, '/');
            if (s) {
                *s = 0;
                char *q = strrchr(rom, '/');
                CAT(sy, "%s", q ? q + 1 : "");
                *s = '/';
            }
        } else {
            CAT(cfgd, "%s", p);
            *strrchr(cfgd, '/') = 0;
            *strrchr(cfgd, '/') = 0;
        }
    }
    char *g = strrchr(rom, '/');
    printf("{\"running\":%s,\"retroarch\":%s,\"name\":", on ? "true" : "false", ra ? "true" : "false");
    js(nm);
    fputs(",\"core\":", stdout);
    js(so);
    fputs(",\"core_name\":", stdout);
    js(co);
    fputs(",\"system\":", stdout);
    js(sy);
    fputs(",\"rom\":", stdout);
    js(g ? g + 1 : "");
    fputs(",\"config\":", stdout);
    js(cfgd);
    puts("}");
    return 0;
}

static int colour(const char *k, const char *v) {
    static const char *n[] = {"brightness", "contrast", "saturation", "hue"};
    qp_screen s;
    if (scr_open(&s, 0))
        return fail("no screen");
    if (k && v)
        for (int i = 0; i < 4; i++)
            if (!strcmp(k, n[i]))
                scr_colour(&s, k, atoi(v));
    fputs("{\"ok\":true,\"now\":{", stdout);
    int m = 0;
    for (int i = 0; i < 4; i++) {
        int c = scr_colour(&s, n[i], -1);
        if (c >= 0)
            printf("%s\"%s\":%d", m++ ? "," : "", n[i], c);
    }
    puts("}}");
    scr_close(&s);
    return 0;
}

static int banner(const char *t) {
    unlink(BANNER);
    int f = open(BANNER, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW, 0644);
    if (f < 0)
        return 1;
    int r = write(f, t, strlen(t)) < 0;
    close(f);
    return r;
}

int page_cli(qp_hw *h, int n, char **a) {
    if (n && !strcmp(a[0], "playing"))
        return playing();
    if (n && !strcmp(a[0], "colour"))
        return colour(n > 1 ? a[1] : 0, n > 2 ? a[2] : 0);
    if (n > 1 && !strcmp(a[0], "banner"))
        return banner(a[1]);
    if (n > 1 && !strcmp(a[0], "page"))
        return page_main(h, a[1]);
    if (n > 2 && !strcmp(a[0], "set"))
        return set_main(h, a[1], a[2], n > 3 ? a[3] : "");
    if (n > 1 && !strcmp(a[0], "do")) {
        plain_out = 1;
        return game_do(h, a[1]);
    }
    if (n > 1 && !strcmp(a[0], "sound"))
        return sound_step(h, !strcmp(a[1], "follow"));
    if (n > 1 && !strcmp(a[0], "launch"))
        return esapi(a[1]) ? 1 : 0;
    if (n > 1 && !strcmp(a[0], "note")) {
        note_add(a[1], n > 2 ? a[2] : "");
        return 0;
    }
    return act_main(h, n, a);
}
