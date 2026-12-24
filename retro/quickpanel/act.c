#include "qp.h"
#include "conf.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <stdarg.h>
#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <limits.h>
#include <math.h>
#include <netdb.h>
#include <poll.h>
#include <pwd.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#define CAT(o, ...) snprintf(o, sizeof o, __VA_ARGS__)
#define HOME "/home/ark"
#define RA HOME "/.config/retroarch"
#define STATE "/dev/shm/quickpanel" /* gone after a restart, like every power setting */
#define PA "--server=unix:/run/user/1000/pulse/native"
static int plain_out; /* 1 = asked by the panel: a problem is a message for the player, not JSON */

static int fail(const char *m) {
    printf(plain_out ? "M\t%s\n" : "{\"ok\":false,\"error\":\"%s\"}\n", m);
    return 1;
}

static int ok(void) {
    if (!plain_out)
        puts("{\"ok\":true}");
    return 0;
}

static void js(const char *s) {
    putchar('"');
    for (; *s; s++) {
        unsigned char c = *s;
        if (c == '"' || c == '\\')
            putchar('\\');
        if (c >= 32)
            putchar(c);
    }
    putchar('"');
}

/* run a program without a shell (network names can hold anything), at most secs seconds; its text goes to out */
static int run(int secs, char *out, size_t n, const char *a0, ...) {
    const char *av[24];
    int c = 0;
    va_list v;
    va_start(v, a0);
    for (const char *a = a0; a && c < 23; a = va_arg(v, const char *))
        av[c++] = a;
    av[c] = 0;
    va_end(v);
    int p[2];
    if (pipe(p))
        return -1;
    fflush(stdout);
    pid_t k = fork();
    if (!k) {
        dup2(p[1], 1);
        int z = open("/dev/null", O_RDWR);
        dup2(z, 0);
        dup2(z, 2);
        close(p[0]);
        close(p[1]);
        setpgid(0, 0);
        setenv("LC_ALL", "C.UTF-8", 1);
        setenv("TERM", "dumb", 1);
        execvp(av[0], (char **)av);
        _exit(127);
    }
    close(p[1]);
    if (k < 0) {
        close(p[0]);
        return -1;
    }
    size_t got = 0;
    int64_t end = now_us() + secs * 1000000LL;
    int late = 0;
    char junk[512];
    for (;;) {
        int w = (end - now_us()) / 1000;
        if (w <= 0) {
            late = 1;
            break;
        }
        struct pollfd f = {p[0], POLLIN, 0};
        if (poll(&f, 1, w) <= 0)
            continue;
        int room = out && got < n - 1;
        ssize_t r = read(p[0], room ? out + got : junk, room ? n - 1 - got : sizeof junk);
        if (r <= 0)
            break;
        if (room)
            got += r;
    }
    if (late)
        kill(-k, SIGKILL);
    close(p[0]);
    if (out)
        out[got] = 0;
    int st;
    waitpid(k, &st, 0);
    return late ? 124 : WIFEXITED(st) ? WEXITSTATUS(st) : -1;
}

static char big[65536];

/* --- picture and sound --- */
static int bright(qp_hw *h, const char *v) {
    char p[200], b[16];
    if (!h->backlight[0])
        return fail("no brightness control");
    CAT(p, "%s/brightness", h->backlight);
    if (v) {
        int pc = (*v == '+' || *v == '-') ? (int)lround(rdl(p, 0) * 100.0 / h->bl_max) + atoi(v) : atoi(v);
        if (pc < 1)
            pc = 1;
        if (pc > 100)
            pc = 100;
        int r = lround(pc * h->bl_max / 100.0);
        CAT(b, "%d", r < 1 ? 1 : r);
        if (wr(p, b))
            return fail("needs root");
    }
    long c = rdl(p, 0);
    printf("{\"ok\":true,\"percent\":%ld,\"raw\":%ld,\"max\":%d}\n", lround(c * 100.0 / h->bl_max), c, h->bl_max);
    return 0;
}

/* the earbuds' sound: 1 = PulseAudio (some dArkOS versions), 2 = BlueALSA (dArkOS itself), 0 = none */
static int bt_sink(char *o, size_t n) {
    if (!run(3, big, sizeof big, "bluealsactl", "--quiet", "list-pcms", NULL))
        for (char *l = strtok(big, "\n"); l; l = strtok(0, "\n"))
            if (strstr(l, "/a2dp") && strlen(l) > 5 && !strcmp(l + strlen(l) - 5, "/sink")) {
                snprintf(o, n, "%s", l);
                return 2;
            }
    if (run(3, big, sizeof big, "pactl", PA, "list", "short", "sinks", NULL))
        return 0;
    for (char *l = strtok(big, "\n"); l; l = strtok(0, "\n")) {
        char s[160];
        if (sscanf(l, "%*s %159s", s) == 1 && !strncmp(s, "bluez_", 6)) {
            snprintf(o, n, "%s", s);
            return 1;
        }
    }
    return 0;
}

static int ba_volume(const char *pcm) {
    run(3, big, sizeof big, "bluealsactl", "volume", pcm, NULL);
    char *q = strstr(big, "olume");
    if (!q)
        q = big;
    while (*q && (*q < '0' || *q > '9'))
        q++;
    return *q ? atoi(q) : -1;
} /* 0..127 */

static int volume(qp_hw *h, const char *v) {
    char s[160], a[32];
    int bt = bt_sink(s, sizeof s);
    char *q;
    if (bt == 2) {
        int now = ba_volume(s);
        if (now < 0)
            return fail("no volume control");
        int pc = lround(now * 100 / 127.0);
        if (v) {
            pc = *v == '+' || *v == '-' ? pc + atoi(v) : atoi(v);
            if (pc < 0)
                pc = 0;
            if (pc > 100)
                pc = 100;
            CAT(a, "%ld", lround(pc * 1.27));
            if (run(3, 0, 0, "bluealsactl", "volume", s, a, NULL))
                return fail("volume was not accepted");
        }
        printf("{\"ok\":true,\"percent\":%d,\"on\":\"bluetooth\"}\n", pc);
        return 0;
    }
    if (v) {
        int d = *v == '+' || *v == '-';
        int k = abs(atoi(v));
        if (k > 100)
            k = 100;
        if (bt) {
            CAT(a, "%s%d%%", d ? (*v == '+' ? "+" : "-") : "", k);
            if (run(3, 0, 0, "pactl", PA, "set-sink-volume", s, a, NULL))
                return fail("volume was not accepted");
        } else {
            CAT(a, "%d%%%s", k, d ? (*v == '+' ? "+" : "-") : "");
            if (run(3, 0, 0, "amixer", "-q", "-M", "sset", h->amix_vol, a, NULL))
                return fail("volume was not accepted");
        }
    }
    if (bt)
        run(3, big, sizeof big, "pactl", PA, "get-sink-volume", s, NULL);
    else
        run(3, big, sizeof big, "amixer", "-M", "sget", h->amix_vol, NULL);
    int pc = -1;
    for (q = big; (q = strchr(q, '%')); q++) {
        char *b = q;
        while (b > big && b[-1] >= '0' && b[-1] <= '9')
            b--;
        if (b < q) {
            pc = atoi(b);
            break;
        }
    }
    if (pc < 0)
        return fail("no volume control");
    printf("{\"ok\":true,\"percent\":%d,\"on\":\"%s\"}\n", pc, bt ? "bluetooth" : "console");
    return 0;
}

static int mute(qp_hw *h) {
    char s[160];
    int ek = bt_sink(s, sizeof s);
    if (ek == 1)
        return run(3, 0, 0, "pactl", PA, "set-sink-mute", s, "toggle", NULL) ? fail("mute was not accepted") : ok();
    char *q = 0, b[24];
    long raw = 0;
    if (ek == 2)
        raw = ba_volume(s);
    else {
        run(3, big, sizeof big, "amixer", "sget", h->amix_vol, NULL);
        q = strstr(big, "Front Left: ");
        if (!q)
            q = strstr(big, "Mono: ");
    }
    if (q) {
        while (*q && (*q < '0' || *q > '9'))
            q++;
        raw = atol(q);
    }
    const char *f = STATE ".mute";
    long was = rdl(f, -1);
    if (raw > 0) {
        CAT(b, "%ld", raw);
        int fd = open(f, O_CREAT | O_TRUNC | O_WRONLY | O_NOFOLLOW, 0644);
        if (fd >= 0)
            close(fd);
        wr(f, b);
        strcpy(b, "0");
    } else {
        if (was <= 0)
            return fail("volume is already 0");
        CAT(b, "%ld", was);
        unlink(f);
    }
    return (ek == 2 ? run(3, 0, 0, "bluealsactl", "volume", s, b, NULL)
                    : run(3, 0, 0, "amixer", "-q", "sset", h->amix_vol, b, NULL))
               ? fail("mute was not accepted")
               : (printf("{\"ok\":true,\"muted\":%s}\n", raw > 0 ? "true" : "false"), 0);
}

static int output(qp_hw *h, const char *v) {
    if (!h->amix_path[0])
        return fail("this console has no output switch");
    if (v) {
        int i = 0;
        while (i < h->n_paths && strcasecmp(v, h->paths[i]))
            i++;
        if (i == h->n_paths)
            return fail("no such output");
        if (run(3, 0, 0, "amixer", "-q", "sset", h->amix_path, h->paths[i], NULL))
            return fail("output was not accepted");
        if (strstr(h->device, "MINILOONG")) {
            if (access("/sys/class/gpio/gpio16", F_OK)) {
                wr("/sys/class/gpio/export", "16");
                wr("/sys/class/gpio/gpio16/direction", "out");
            }
            wr("/sys/class/gpio/gpio16/value", strstr(h->paths[i], "SPK") ? "1" : "0");
        }
    } /* its speaker has a switch of its own, as dArkOS does it */
    run(3, big, sizeof big, "amixer", "sget", h->amix_path, NULL);
    char now[24] = "";
    char *q = strstr(big, "Item0: '");
    if (q)
        sscanf(q + 8, "%23[^']", now);
    printf("{\"ok\":true,\"now\":\"%s\",\"choices\":[", now);
    for (int i = 0; i < h->n_paths; i++)
        printf("%s\"%s\"", i ? "," : "", h->paths[i]);
    puts("]}");
    return 0;
}

static const char *wlan(void) {
    static char name[32];
    glob_t g;
    if (!glob("/sys/class/net/*/wireless", 0, 0, &g) || !glob("/sys/class/net/wlan*", 0, 0, &g)) {
        const char *s = g.gl_pathv[0] + strlen("/sys/class/net/");
        CAT(name, "%.*s", (int)strcspn(s, "/"), s);
        globfree(&g);
    }
    return name;
}

static int radio(const char *type, const char *to);
static int wifi_power(void);

/* joins a network and says how far it is: each "B" line is shown on the network's own row while this runs */
static const char *wifi_step(const char *iface) {
    char o[160];
    if (run(3, o, sizeof o, "nmcli", "-t", "-f", "GENERAL.STATE", "device", "show", iface, NULL))
        return 0;
    char *n = strchr(o, ':');
    switch (n ? atoi(n + 1) : 0) { /* NetworkManager's own numbers */
    case 40:
    case 50:
        return "Connecting…";
    case 60:
        return "Checking password…";
    case 70:
        return "Getting address…";
    case 80:
    case 90:
        return "Almost there…";
    }
    return 0;
}

/* `said` gets nmcli's words when it did not work */
static int wifi_join(const char *iface, char *said, size_t n, char *const *cmd) {
    printf("B\tConnecting…\n");
    fflush(stdout);
    *said = 0;
    FILE *t = tmpfile();
    pid_t k = fork();
    if (k < 0) {
        if (t)
            fclose(t);
        return -1;
    }
    if (!k) {
        int z = open("/dev/null", O_RDWR);
        dup2(z, 0);
        dup2(t ? fileno(t) : z, 1);
        dup2(t ? fileno(t) : z, 2);
        setenv("LC_ALL", "C.UTF-8", 1);
        execvp(cmd[0], cmd);
        _exit(127);
    }
    const char *was = "Connecting…";
    int st;
    for (int64_t end = now_us() + 45000000LL; waitpid(k, &st, WNOHANG) != k; usleep(400000)) {
        if (now_us() > end) {
            kill(k, SIGKILL);
            waitpid(k, &st, 0);
            if (t)
                fclose(t);
            return 124;
        }
        const char *now = wifi_step(iface);
        if (now && strcmp(now, was)) {
            printf("B\t%s\n", now);
            fflush(stdout);
            was = now;
        }
    }
    if (t) {
        rewind(t);
        said[fread(said, 1, n - 1, t)] = 0;
        fclose(t);
    }
    return WIFEXITED(st) ? WEXITSTATUS(st) : -1;
}

/* --- Wi-Fi: nmcli's -t output, where "\:" is a colon inside a name --- */
static int fields(char *l, char **f, int n) {
    int c = 0;
    char *w = l;
    f[c++] = w;
    for (char *r = l; *r; r++) {
        if (*r == '\\' && r[1])
            *w++ = *++r;
        else if (*r == ':' && c < n) {
            *w++ = 0;
            f[c++] = w;
        } else
            *w++ = *r;
    }
    *w = 0;
    return c;
}

/* 1 = in range now, and `sec` is its kind of lock. It looks again: the last list can be minutes old, and then
 * NetworkManager says a network that is right here does not exist */
static int wifi_look(const char *name, char *sec, size_t n) {
    puts("B\tLooking for it…");
    fflush(stdout);
    for (int go = 0; go < 3; go++) {
        if (go)
            sleep(2);
        if (run(18, big, sizeof big, "nmcli", "-t", "-f", "SECURITY,SSID", "device", "wifi", "list", "--rescan", "yes", NULL))
            continue;
        for (char *sv, *l = strtok_r(big, "\n", &sv); l; l = strtok_r(0, "\n", &sv)) {
            char *f[3];
            if (fields(l, f, 2) == 2 && !strcmp(f[1], name)) {
                snprintf(sec, n, "%s", f[0]);
                return 1;
            }
        }
    }
    return 0;
}

#define WIFI_NO(o) (strstr(o, "ecrets were required") || strstr(o, "802.1X supplicant"))
#define WIFI_PASS "/run/quickpanel.wifipass" /* the saved network whose password was refused: the list asks for a new one */

static int wifi_refused(const char *name) {
    char l[80] = "";
    FILE *f = fopen(WIFI_PASS, "re");
    if (f) {
        if (!fgets(l, sizeof l, f))
            *l = 0;
        fclose(f);
    }
    return *name && !strcmp(l, name);
}

/* the Wi-Fi network in use. NetworkManager lists it as soon as it starts connecting: `up` is 1 only once it is connected */
static void wifi_using(char *name, size_t n, int *up) {
    *name = 0;
    *up = 0;
    if (run(4, big, sizeof big, "nmcli", "-t", "-f", "NAME,TYPE,STATE", "connection", "show", "--active", NULL))
        return;
    for (char *sv, *l = strtok_r(big, "\n", &sv); l && !*up; l = strtok_r(0, "\n", &sv)) {
        char *f[4];
        if (fields(l, f, 3) == 3 && strstr(f[1], "wireless")) {
            snprintf(name, n, "%s", f[0]);
            *up = !strcmp(f[2], "activated");
        }
    }
}

/* joins `name`: a saved network, or with `fresh` a new one (`pass` may be empty). 0, or `why` says what went wrong; the
 * network from before is then back */
static int wifi_to(const char *name, int fresh, const char *pass, char *why, size_t n) {
    char before[80] = "", sec[64] = "", said[600] = "";
    const char *w = wlan();
    int joined;
    wifi_using(before, sizeof before, &joined);
    int here = wifi_look(name, sec, sizeof sec), wep = strstr(sec, "WEP") != 0, wpa_ = strstr(sec, "WPA") != 0;
    size_t len = pass ? strlen(pass) : 0;
    if (fresh) {
        const char *no = !here                    ? "This network is not in range now"
                         : strstr(sec, "802.1X") ? "This network needs a user name. The panel can't do that"
                         : wpa_ && (len < 8 || len > 64) ? "A Wi-Fi password has at least 8 characters"
                                                         : 0;
        if (no) {
            snprintf(why, n, "%s", no);
            return -1;
        }
        run(6, 0, 0, "nmcli", "connection", "delete", "id", name, NULL); /* one with a refused password */
        int r = run(10, 0, 0, "nmcli", "connection", "add", "type", "wifi", "con-name", name, "ifname", w, "ssid", name,
                    "connection.autoconnect", "no", NULL);
        if (!r && wep)
            r = run(6, 0, 0, "nmcli", "connection", "modify", "id", name, "wifi-sec.key-mgmt", "none", "wifi-sec.wep-key0",
                    pass, NULL);
        else if (!r && wpa_)
            r = run(6, 0, 0, "nmcli", "connection", "modify", "id", name, "wifi-sec.key-mgmt",
                    strstr(sec, "WPA1") || strstr(sec, "WPA2") ? "wpa-psk" : "sae", "wifi-sec.psk", pass, NULL);
        else if (!r && strstr(sec, "OWE"))
            r = run(6, 0, 0, "nmcli", "connection", "modify", "id", name, "wifi-sec.key-mgmt", "owe", NULL);
        if (r) {
            run(6, 0, 0, "nmcli", "connection", "delete", "id", name, NULL);
            snprintf(why, n, "The console could not save this network");
            return -1;
        }
    }
    int64_t start = now_us();
    char *up[] = {"nmcli", "--wait", "30", "connection", "up", "id", (char *)name, 0};
    int r = wifi_join(w, said, sizeof said, up), tries = 1, refused = r && WIFI_NO(said);
    /* up to twice more: small Wi-Fi chips often need it. The second time without the extra of WPA3, which many of them
     * stumble over on routers and phones that offer WPA2 and WPA3 together */
    for (int go = 2; r && here && go < 4 && now_us() - start < 70000000LL; go++) {
        if (go == 2 && fresh && wpa_ && (strstr(sec, "WPA1") || strstr(sec, "WPA2")))
            run(6, 0, 0, "nmcli", "connection", "modify", "id", name, "wifi-sec.pmf", "disable", NULL);
        printf("B\tTrying again…\n");
        fflush(stdout);
        sleep(2);
        r = wifi_join(w, said, sizeof said, up);
        tries++;
        refused += r && WIFI_NO(said);
    }
    if (!r) {
        if (fresh)
            run(6, 0, 0, "nmcli", "connection", "modify", "id", name, "connection.autoconnect", "yes", NULL);
        if (wifi_refused(name))
            unlink(WIFI_PASS);
        return 0;
    }
    int secret = refused == tries; /* one refusal can also be a weak signal */
    snprintf(why, n, "%s",
             !here                                           ? "This network is not in range now"
             : secret && fresh                               ? "The password was not accepted"
             : secret                                        ? "The password was not accepted. Choose it again to type a new one"
             : refused                                       ? "Could not log in. Go nearer, or check the password"
             : strstr(said, "IP conf") || strstr(said, "IP address") ? "It connected, but the router gave no address"
                                                                     : "The network did not answer. Go nearer and try again");
    if (fresh)
        run(6, 0, 0, "nmcli", "connection", "delete", "id", name, NULL);
    else if (secret && here) {
        FILE *f = fopen(WIFI_PASS, "we");
        if (f) {
            fputs(name, f);
            fclose(f);
        }
    }
    if (*before && strcmp(before, name)) {
        puts("B\tGoing back…");
        fflush(stdout);
        run(25, 0, 0, "nmcli", "--wait", "20", "connection", "up", "id", before, NULL);
    }
    return -1;
}

static int wifi(int ac, char **a) {
    const char *c = ac ? a[0] : "list";
    if (!strcmp(c, "list") || !strcmp(c, "scan")) {
        static char known[16384];
        run(6, known, sizeof known, "nmcli", "-t", "-f", "NAME,TYPE,ACTIVE", "connection", "show", NULL);
        char *kn[64];
        int nk = 0, use = -1;
        for (char *s, *l = strtok_r(known, "\n", &s); l && nk < 64; l = strtok_r(0, "\n", &s)) {
            char *f[3];
            if (fields(l, f, 3) >= 3 && strstr(f[1], "wireless")) {
                if (!strcmp(f[2], "yes"))
                    use = nk;
                kn[nk++] = f[0];
            }
        } /* the list itself may not mark the network in use just after start */
        if (run(18, big, sizeof big, "nmcli", "-t", "-f", "IN-USE,SIGNAL,SECURITY,SSID", "device", "wifi", "list",
                "--rescan", *c == 's' ? "yes" : "no", NULL))
            return fail("Wi-Fi did not answer");
        fputs("{\"ok\":true,\"networks\":[", stdout);
        int n = 0;
        char *seen[64];
        int ns = 0;
        for (char *s, *l = strtok_r(big, "\n", &s); l; l = strtok_r(0, "\n", &s)) {
            char *f[5];
            if (fields(l, f, 4) < 4 || !*f[3])
                continue;
            int d = 0;
            for (int i = 0; i < ns; i++)
                d |= !strcmp(seen[i], f[3]);
            if (d || ns == 64)
                continue;
            seen[ns++] = f[3];
            int sv = 0;
            for (int i = 0; i < nk; i++)
                sv |= !strcmp(kn[i], f[3]);
            printf("%s{\"name\":", n++ ? "," : "");
            js(f[3]);
            printf(",\"signal\":%d,\"locked\":%s,\"saved\":%s,\"connected\":%s}", atoi(f[1]),
                   *f[2] && strcmp(f[2], "--") ? "true" : "false", sv ? "true" : "false",
                   *f[0] == '*' || (use >= 0 && !strcmp(kn[use], f[3])) ? "true" : "false");
        }
        puts("]}");
        return 0;
    }
    if (!strcmp(c, "connect") && ac == 2)
        return run(30, 0, 0, "nmcli", "--wait", "25", "connection", "up", "id", a[1], NULL)
                   ? fail("could not connect; is that network saved and in range?")
                   : ok();
    if (!strcmp(c, "radio") && ac == 2)
        return radio("wlan", a[1]);
    if (!strcmp(c, "power"))
        return wifi_power() ? fail("the Wi-Fi chip did not take it") : ok();
    return fail("wifi list | scan | connect NAME | radio on/off | power");
}

/* --- really off --- */
/* A blocked radio stops sending, but a USB radio (nearly every one in these consoles) stays awake and keeps using
 * power. So once everything on that USB device is blocked, the device itself is switched off, and on again before it is
 * used. Which ones were switched off is kept in memory only: after a restart they all have power again. */
#define CUT "/dev/shm/quickpanel.radio" /* lines "type usb-folder"; type: wlan or bluetooth */

static int usb_of(const char *sys, char *o, size_t n) {
    char p[PATH_MAX], f[PATH_MAX + 24];
    if (!realpath(sys, p))
        return 0;
    for (char *s; (s = strrchr(p, '/')) && s > p + 12; *s = 0) {
        snprintf(f, sizeof f, "%s/idVendor", p);
        if (access(f, F_OK))
            continue;
        snprintf(f, sizeof f, "%s/authorized", p);
        if (access(f, F_OK) || strncmp(strrchr(p, '/') + 1, "usb", 3) == 0) /* never a whole USB port */
            return 0;
        snprintf(o, n, "%s", p);
        return 1;
    }
    return 0;
}

/* only radios on it, no storage or network cable */
static int only_radio(const char *usb) {
    char p[400], b[8];
    glob_t g;
    int yes = 0;
    CAT(p, "%s/*:*/bInterfaceClass", usb);
    if (glob(p, 0, 0, &g))
        return 0;
    for (size_t i = 0; i < g.gl_pathc; i++) {
        rd(g.gl_pathv[i], b, sizeof b);
        yes = !strcmp(b, "ff") || !strcmp(b, "e0");
        if (!yes)
            break;
    }
    globfree(&g);
    return yes;
}

/* not switched off; only reads files the kernel keeps */
#define RADIO "/sys/class/rfkill/rfkill*/type"

int radio_on(const char *type) {
    glob_t g;
    int on = 0;
    if (glob(RADIO, 0, 0, &g))
        return 0;
    for (size_t i = 0; i < g.gl_pathc; i++) {
        char b[24], p[120];
        if (rd(g.gl_pathv[i], b, sizeof b) <= 0 || strcmp(b, type))
            continue;
        CAT(p, "%.*s/soft", (int)(strrchr(g.gl_pathv[i], '/') - g.gl_pathv[i]), g.gl_pathv[i]);
        on |= !rdl(p, 1);
    }
    globfree(&g);
    return on;
}

int radio_was_cut(const char *type) {
    char l[400];
    int yes = 0;
    FILE *f = fopen(CUT, "re");
    while (f && !yes && fgets(l, sizeof l, f))
        yes = !strncmp(l, type, strlen(type)) && l[strlen(type)] == ' ';
    if (f)
        fclose(f);
    return yes;
}

/* takes the power from every USB radio that is blocked as a whole */
static void radio_settle(void) {
    glob_t g;

    struct {
        char type[16], usb[300];
        int off;
    } r[8];

    int n = 0;
    if (glob("/sys/class/rfkill/rfkill*", 0, 0, &g))
        return;
    for (size_t i = 0; i < g.gl_pathc && n < 8; i++) {
        char p[200];
        if (!usb_of(g.gl_pathv[i], r[n].usb, sizeof r[n].usb))
            continue;
        CAT(p, "%s/type", g.gl_pathv[i]);
        rd(p, r[n].type, sizeof r[n].type);
        CAT(p, "%s/soft", g.gl_pathv[i]);
        r[n].off = rdl(p, 0) == 1;
        n++;
    }
    globfree(&g);
    for (int i = 0; i < n; i++) {
        int all = r[i].off, first = 1;
        for (int k = 0; k < n; k++)
            if (!strcmp(r[k].usb, r[i].usb)) {
                all &= r[k].off;
                first &= k >= i;
            }
        if (!all || !first || !only_radio(r[i].usb))
            continue;
        int fd = open(CUT, O_CREAT | O_APPEND | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0644);
        FILE *f = fd < 0 ? 0 : fdopen(fd, "a");
        if (!f)
            return;
        for (int k = 0; k < n; k++)
            if (!strcmp(r[k].usb, r[i].usb))
                fprintf(f, "%s %s\n", r[k].type, r[k].usb);
        fclose(f);
        char p[340];
        CAT(p, "%s/authorized", r[i].usb);
        wr(p, "0");
    }
}

/* gives this kind of radio its power back and waits until the kernel has it again */
static void radio_wake(const char *type) {
    char l[16][340], kind[16], dir[300];
    int n = 0, mine = 0, shared = 0;
    FILE *f = fopen(CUT, "re");
    if (!f)
        return;
    while (n < 16 && fgets(l[n], sizeof l[n], f))
        n++;
    fclose(f);
    char back[300] = "";
    for (int i = 0; i < n; i++)
        if (sscanf(l[i], "%15s %299[^\n]", kind, dir) == 2 && !strcmp(kind, type)) {
            char p[340];
            CAT(p, "%s/authorized", dir);
            wr(p, "1");
            CAT(back, "%s", dir);
            mine = 1;
        }
    if (!mine)
        return;
    unlink(CUT);
    int fd = open(CUT, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0644);
    f = fd < 0 ? 0 : fdopen(fd, "w");
    for (int i = 0; i < n; i++)
        if (sscanf(l[i], "%15s %299[^\n]", kind, dir) == 2) {
            if (strcmp(dir, back)) {
                if (f)
                    fputs(l[i], f);
            } else if (strcmp(kind, type))
                shared = 1;
        }
    if (f)
        fclose(f);
    if (!radio_was_cut("wlan") && !radio_was_cut("bluetooth"))
        unlink(CUT);
    for (int i = 0; i < 40; i++) { /* the driver starts again, some load their program first */
        glob_t g;
        int there = 0;
        if (!glob("/sys/class/rfkill/rfkill*/type", 0, 0, &g)) {
            for (size_t k = 0; k < g.gl_pathc; k++) {
                char b[16];
                rd(g.gl_pathv[k], b, sizeof b);
                there |= !strcmp(b, type);
            }
            globfree(&g);
        }
        if (there)
            break;
        usleep(200000);
    }
    if (shared) /* one chip for both: the other half stays off */
        radio_block(*type == 'w' ? "bluetooth" : "wlan", 1);
}

static int bt_unit(void) {
    return !access("/sys/fs/cgroup/system.slice/bluetooth.service", F_OK) ||
           !access("/sys/fs/cgroup/systemd/system.slice/bluetooth.service", F_OK);
}

/* 1 = a radio without power was turned on somewhere else (the console's own menu): it has to be woken up. Only reads
 * files. */
int radio_check(void) {
    static int bt_was = -1;
    if (access(CUT, F_OK)) {
        bt_was = -1;
        return 0;
    }
    if (radio_was_cut("wlan")) {
        char l[128];
        int on = 0;
        FILE *f = fopen("/var/lib/NetworkManager/NetworkManager.state", "re");
        while (f && fgets(l, sizeof l, f))
            on |= !strncmp(l, "WirelessEnabled=true", 20);
        if (f)
            fclose(f);
        if (on)
            return 1;
    }
    if (radio_was_cut("bluetooth")) {
        int now = bt_unit(), started = !bt_was && now;
        bt_was = now;
        if (started)
            return 1;
    }
    return 0;
}

/* the one place that turns a radio on or off */
static int radio(const char *type, const char *to) {
    int wl = !strcmp(type, "wlan"), on = to && !strcmp(to, "on");
    if (!strcmp(type, "settle")) {
        radio_settle();
        return ok();
    }
    if (!wl && strcmp(type, "bluetooth"))
        return fail("radio wlan|bluetooth on|off");
    if (on) {
        radio_wake(type);
        radio_block(type, 0);
        if (wl)
            run(6, 0, 0, "nmcli", "radio", "wifi", "on", NULL);
        return ok();
    }
    if (wl)
        run(6, 0, 0, "nmcli", "radio", "wifi", "off", NULL);
    else
        run(5, 0, 0, "bluetoothctl", "power", "off", NULL);
    radio_block(type, 1);
    radio_settle();
    return ok();
}

/* --- how much power Wi-Fi uses while it is on. NetworkManager and some consoles' own scripts set this again with every
 * connection, so the panel in the background calls this again too; it only writes what is different --- */
static const int WIFI_MBM[] = {0, 1300, 700}; /* full (the chip decides), medium, low */

/* strength in dBm, or -1; sleep 0 / 1, or -1 when the chip doesn't say */
static void wifi_now(const char *w, float *dbm, int *sleeps) {
    char o[2048];
    *dbm = *sleeps = -1;
    if (!*w)
        return;
    if (!run(4, o, sizeof o, "iw", "dev", w, "info", NULL)) {
        char *t = strstr(o, "txpower ");
        if (t)
            *dbm = atof(t + 8);
    }
    if (!run(4, o, sizeof o, "iw", "dev", w, "get", "power_save", NULL) && strstr(o, "ower save:"))
        *sleeps = strstr(o, ": on") != 0;
}

static int wifi_power(void) {
    char tx[8], ps[8], mbm[16];
    const char *w = wlan();
    int has_tx = !conf_get(CONF, "wifitx", tx, sizeof tx), has_ps = !conf_get(CONF, "wifips", ps, sizeof ps);
    if (!*w || (!has_tx && !has_ps))
        return 0; /* never chosen: the console keeps its own */
    float dbm;
    int sleeps, bad = 0;
    wifi_now(w, &dbm, &sleeps);
    if (has_ps && sleeps != (atoi(ps) != 0))
        bad |= run(5, 0, 0, "iw", "dev", w, "set", "power_save", atoi(ps) ? "on" : "off", NULL);
    int step = has_tx ? atoi(tx) : -1;
    if (step == 0 && access(STATE "/wifitx", F_OK))
        return bad; /* was never lowered since the start */
    if (step == 0) {
        if (!run(5, 0, 0, "iw", "dev", w, "set", "txpower", "auto", NULL))
            unlink(STATE "/wifitx");
    } else if (step == 1 || step == 2) {
        CAT(mbm, "%d", WIFI_MBM[step]);
        mkdir(STATE, 0755);
        if (fabsf(dbm - WIFI_MBM[step] / 100.f) > .5f) {
            bad |= run(5, 0, 0, "iw", "dev", w, "set", "txpower", "fixed", mbm, NULL);
            close(open(STATE "/wifitx", O_CREAT | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0644));
        }
    }
    return bad;
}

/* --- Bluetooth --- */
static int mac_ok(const char *m) {
    int n = 0;
    for (; *m; m++, n++)
        if (n % 3 == 2 ? *m != ':' : !strchr("0123456789abcdefABCDEF", *m))
            return 0;
    return n == 17;
}

/* dArkOS keeps Bluetooth switched off as a whole until someone turns it on in Options; bttoggle.sh is what that menu
 * runs */
static int bt_service(void) {
    return !run(4, 0, 0, "systemctl", "is-active", "--quiet", "bluetooth", NULL);
}

static void bt_wake(void) {
    radio_wake("bluetooth");
    radio_block("bluetooth", 0);
    if (bt_service())
        return;
    if (!access("/usr/local/bin/bttoggle.sh", X_OK) &&
        run(4, 0, 0, "systemctl", "is-enabled", "--quiet", "bluetooth", NULL))
        run(30, 0, 0, "/bin/bash", "/usr/local/bin/bttoggle.sh", NULL);
    if (!bt_service())
        run(10, 0, 0, "systemctl", "start", "bluetooth", NULL);
    for (int i = 0; i < 10; i++) {
        if (!run(2, big, sizeof big, "bluetoothctl", "show", NULL) && strstr(big, "Controller"))
            break;
        usleep(300000);
    }
}

static int bt(int ac, char **a) {
    const char *c = ac ? a[0] : "list";
    if (!strcmp(c, "list")) {
        if (run(5, big, sizeof big, "bluetoothctl", "devices", NULL))
            return fail("Bluetooth is off");
        char all[4096];
        CAT(all, "%s", big);
        fputs("{\"ok\":true,\"devices\":[", stdout);
        int n = 0;
        for (char *s, *l = strtok_r(all, "\n", &s); l; l = strtok_r(0, "\n", &s)) {
            char m[18], nm[80] = "";
            if (sscanf(l, "Device %17s %79[^\n]", m, nm) < 1 || !mac_ok(m))
                continue;
            run(5, big, sizeof big, "bluetoothctl", "info", m, NULL);
            char *b = strstr(big, "Battery Percentage: ");
            int bp = -1;
            if (b)
                sscanf(b, "Battery Percentage: 0x%*x (%d)", &bp);
            printf("%s{\"id\":\"%s\",\"name\":", n++ ? "," : "", m);
            js(nm);
            printf(",\"sound\":%s,\"paired\":%s,\"connected\":%s,\"battery\":%d}",
                   strstr(big, "Icon: audio") ? "true" : "false", strstr(big, "Paired: yes") ? "true" : "false",
                   strstr(big, "Connected: yes") ? "true" : "false", bp);
        }
        puts("]}");
        return 0;
    }
    if (strcmp(c, "disconnect"))
        bt_wake();
    char last[24];
    if (!strcmp(c, "reconnect")) {
        rd(HOME "/.config/quickpanel-last-bt", last, sizeof last);
        if (!mac_ok(last)) {
            run(5, big, sizeof big, "bluetoothctl", "devices", "Paired", NULL);
            if (sscanf(big, "Device %17s", last) != 1)
                return fail("no earbuds are paired");
        }
    } else if (ac == 2 && mac_ok(a[1]))
        CAT(last, "%s", a[1]);
    else
        return fail("bt list | connect ID | disconnect ID | reconnect");
    if (!strcmp(c, "disconnect"))
        return run(10, 0, 0, "bluetoothctl", "disconnect", last, NULL) ? fail("could not disconnect") : ok();
    run(5, 0, 0, "bluetoothctl", "power", "on", NULL);
    run(15, big, sizeof big, "bluetoothctl", "connect", last, NULL);
    if (!strstr(big, "Connection successful")) {
        run(5, big, sizeof big, "bluetoothctl", "info", last, NULL);
        if (!strstr(big, "Connected: yes"))
            return fail("they did not answer; are they out of the case?");
    }
    int f = open(HOME "/.config/quickpanel-last-bt", O_CREAT | O_TRUNC | O_WRONLY | O_NOFOLLOW, 0644);
    if (f >= 0) {
        if (write(f, last, 17) < 0) {
        }
        close(f);
    }
    return ok();
} /* bt-sink-switch.sh moves the sound over by itself */

/* --- shaders: one small file per system that points at a shader, exactly what Dave's scripts write --- */
static int owner(const char *p) {
    struct passwd *u = getpwnam("ark");
    return u ? chown(p, u->pw_uid, u->pw_gid) : -1;
}

static int plain(const char *s) {
    return *s && *s != '.' && !strchr(s, '/') && !strchr(s, '"') && !strchr(s, '\n');
}

static int ra_game(int *pid, char *core, size_t cn, char *rom, size_t rn) {
    glob_t g;
    *pid = 0;
    if (glob("/proc/[0-9]*/comm", 0, 0, &g))
        return 0;
    for (size_t i = 0; i < g.gl_pathc && !*pid; i++) {
        char b[32];
        rd(g.gl_pathv[i], b, sizeof b);
        if (!strcmp(b, "retroarch") || !strcmp(b, "retroarch32"))
            *pid = atoi(g.gl_pathv[i] + 6);
    }
    globfree(&g);
    if (!*pid)
        return 0;
    char p[64], b[4096];
    CAT(p, "/proc/%d/cmdline", *pid);
    int f = open(p, O_RDONLY);
    ssize_t n = f < 0 ? 0 : read(f, b, sizeof b - 1);
    if (f >= 0)
        close(f);
    if (n <= 0)
        return 0;
    b[n] = 0;
    *core = *rom = 0;
    for (char *q = b; q < b + n; q += strlen(q) + 1) {
        if (!strcmp(q, "-L") && q + 3 < b + n) {
            q += 3;
            char *s = strrchr(q, '/');
            snprintf(core, cn, "%s", s ? s + 1 : q);
            char *d = strstr(core, "_libretro.so");
            if (d)
                *d = 0;
        } else if (*q == '/' && q != b)
            snprintf(rom, rn, "%s", q);
    }
    return 1;
}

static int shader(int ac, char **a) {
    const char *c = ac ? a[0] : "list";
    glob_t g;
    if (!strcmp(c, "list")) {
        fputs("{\"ok\":true,\"shaders\":[", stdout);
        int n = 0;
        if (!glob(RA "/shaders/*.glslp", 0, 0, &g)) {
            for (size_t i = 0; i < g.gl_pathc; i++) {
                char s[96];
                CAT(s, "%s", strrchr(g.gl_pathv[i], '/') + 1);
                s[strlen(s) - 6] = 0;
                printf("%s", n++ ? "," : "");
                js(s);
            }
            globfree(&g);
        }
        fputs("],\"systems\":[", stdout);
        n = 0;
        const char *pat[] = {RA "/config/*/*.glslp", HOME "/.config/retroarch32/config/*/*.glslp"};
        for (int q = 0; q < 2; q++)
            if (!glob(pat[q], 0, 0, &g)) {
                for (size_t i = 0; i < g.gl_pathc; i++) {
                    char b[256], s[128] = "", *e = strrchr(g.gl_pathv[i], '/');
                    rd(g.gl_pathv[i], b, sizeof b);
                    char *r = strrchr(b, '/');
                    if (r)
                        CAT(s, "%s", r + 1);
                    char *d = strstr(s, ".glslp");
                    if (d)
                        *d = 0;
                    *e = 0;
                    printf("%s{\"system\":\"%.*s\",\"core\":", n++ ? "," : "", (int)strlen(e + 1) - 6, e + 1);
                    js(strrchr(g.gl_pathv[i], '/') + 1);
                    fputs(",\"shader\":", stdout);
                    js(s);
                    putchar('}');
                }
                globfree(&g);
            }
        int pid;
        char core[96] = "", rom[1024] = "";
        if (ra_game(&pid, core, sizeof core, rom, sizeof rom)) {
            char *s = strrchr(rom, '/');
            if (s)
                *s = 0;
            s = strrchr(rom, '/');
            fputs("],\"playing\":", stdout);
            js(s ? s + 1 : "");
            puts("}");
        } else
            puts("],\"playing\":null}");
        return 0;
    }
    if (!strcmp(c, "set") && ac == 4 && plain(a[1]) && plain(a[2]) && plain(a[3])) {
        char d[400], p[640], t[660], s[300];
        int off = !strcmp(a[3], "off");
        int r32 = 0;
        CAT(s, RA "/shaders/%s.glslp", a[3]);
        if (!off && access(s, R_OK))
            return fail("no such shader");
        CAT(d, RA "/config/%s", a[1]);
        if (access(d, F_OK)) {
            char q[400];
            CAT(q, HOME "/.config/retroarch32/config/%s", a[1]);
            if (!access(q, F_OK)) {
                strcpy(d, q);
                r32 = 1;
            }
        }
        CAT(p, "%s/%s.glslp", d, a[2]);
        if (off)
            return unlink(p) && errno != ENOENT ? fail("could not turn it off") : ok();
        if (access(d, F_OK)) {
            if (mkdir(d, 0755))
                return fail("could not save the shader");
            if (owner(d)) {
            }
        }
        CAT(t, "%s.new", p);
        FILE *f = fopen(t, "we");
        if (!f)
            return fail("could not save the shader");
        fprintf(f,
                r32 ? "#reference \"~/.config/retroarch/shaders/%s.glslp\"\n"
                    : "#reference \"../../shaders/%s.glslp\"\n",
                a[3]);
        int bad = fclose(f);
        chmod(t, 0644);
        if (owner(t)) {
        }
        if (bad || rename(t, p)) {
            unlink(t);
            return fail("could not save the shader");
        }
        return ok();
    }
    return fail("shader list | set CORE SYSTEM SHADER/off");
}

/* --- power. The first change keeps what was there, "power restore" puts it back. --- */
static void setl(const char *d, const char *n, long v) {
    char p[300], b[32];
    if (v <= 0)
        return;
    CAT(p, "%s/%s", d, n);
    CAT(b, "%ld", v);
    wr(p, b);
}

static void setg(const char *d, int cpu, const char *g) {
    char p[300], av[300];
    CAT(p, "%s/%s", d, cpu ? "scaling_available_governors" : "available_governors");
    rd(p, av, sizeof av);
    if (!*g || !strstr(av, g))
        return;
    CAT(p, "%s/%s", d, cpu ? "scaling_governor" : "governor");
    wr(p, g);
}

static void limit(const qp_freq *f, int cpu, long lo, long hi) {
    const char *mn = cpu ? "scaling_min_freq" : "min_freq", *mx = cpu ? "scaling_max_freq" : "max_freq";
    if (!f->dir[0])
        return;
    if (f->n) /* the lower end first, so min never passes max */
        setl(f->dir, mn, f->avail[0]);
    setl(f->dir, mx, hi);
    setl(f->dir, mn, lo);
}

static int parts(qp_hw *h, qp_freq **o) {
    int n = 0;
    for (int i = 0; i < h->n_cpu; i++)
        o[n++] = &h->cpu[i];
    if (h->gpu.dir[0])
        o[n++] = &h->gpu;
    if (h->mem.dir[0])
        o[n++] = &h->mem;
    return n;
}

static void show_power(qp_hw *h) {
    qp_hw t = *h;
    qp_freq *o[6];
    int n = parts(&t, o);
    char p[300], m[24];
    rd(STATE ".mode", m, sizeof m);
    printf("{\"ok\":true,\"mode\":\"%s\",\"parts\":[", *m ? m : "system");
    for (int i = 0; i < n; i++) {
        int cpu = i < t.n_cpu;
        const char *k = cpu ? "scaling_" : "";
        qp_freq *f = o[i];
        CAT(p, "%s/%sgovernor", f->dir, k);
        rd(p, f->gov, sizeof f->gov);
        long v[3];
        const char *w[] = {"cur_freq", "min_freq", "max_freq"};
        for (int j = 0; j < 3; j++) {
            CAT(p, "%s/%s%s", f->dir, k, w[j]);
            v[j] = rdl(p, 0) / (cpu ? 1000 : 1000000);
        }
        printf("%s{\"part\":\"%s\",\"governor\":\"%s\",\"now\":%ld,\"min\":%ld,\"max\":%ld,\"steps\":[", i ? "," : "",
               cpu           ? "cpu"
               : f == &t.gpu ? "gpu"
                             : "memory",
               f->gov, v[0], v[1], v[2]);
        for (int j = 0; j < f->n; j++)
            printf("%s%ld", j ? "," : "", f->avail[j] / (cpu ? 1000 : 1000000));
        fputs("]}", stdout);
    }
    printf("],\"cores\":%d}\n", h->cores);
}

static int power(qp_hw *h, const char *m) {
    if (!m) {
        show_power(h);
        return 0;
    }
    if (geteuid())
        return fail("needs root");
    qp_freq *o[6];
    int n = parts(h, o);
    const char *sv = STATE ".was";
    if (!strcmp(m, "restore")) {
        FILE *f = fopen(sv, "re");
        if (!f) {
            show_power(h);
            return 0;
        }
        char d[160], g[24];
        long lo, hi;
        while (fscanf(f, "%159s %23s %ld %ld", d, g, &lo, &hi) == 4)
            for (int i = 0; i < n; i++)
                if (!strcmp(o[i]->dir, d)) {
                    int cpu = i < h->n_cpu;
                    qp_freq *q = o[i];
                    long top = q->n ? q->avail[q->n - 1] : hi;
                    limit(q, cpu, lo, top);
                    char p[300];
                    CAT(p, "%s/%smax_freq", d, cpu ? "scaling_" : "");
                    if (rdl(p, 0) > hi)
                        limit(q, cpu, lo, hi);
                    setg(d, cpu, g);
                } /* still lower than asked = the system's own heat/battery cap: leave it to the system */
        fclose(f);
        unlink(sv);
        unlink(STATE ".mode");
        show_power(h);
        return 0;
    }
    int k = !strcmp(m, "saver") ? 0 : !strcmp(m, "balanced") ? 1 : !strcmp(m, "full") ? 2 : -1;
    if (k < 0)
        return fail("power saver | balanced | full | restore");
    if (access(sv, F_OK)) {
        int fd = open(sv, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW, 0600);
        FILE *f = fd < 0 ? 0 : fdopen(fd, "w");
        if (!f)
            return fail("could not remember the present setting");
        for (int i = 0; i < n; i++)
            fprintf(f, "%s %s %ld %ld\n", o[i]->dir, o[i]->gov, o[i]->min, o[i]->max);
        fclose(f);
    }
    for (int i = 0; i < n; i++) {
        int cpu = i < h->n_cpu;
        qp_freq *f = o[i];
        if (!f->n)
            continue;
        long lo = f->avail[0], hi = f->avail[f->n - 1];
        const char *auto_g = cpu ? "ondemand" : f == &h->mem ? "dmc_ondemand" : "simple_ondemand";
        if (k == 0) {
            setg(f->dir, cpu, auto_g);
            limit(f, cpu, lo, lo);
        } else if (k == 1) {
            setg(f->dir, cpu, auto_g);
            limit(f, cpu, lo, hi);
        } else {
            limit(f, cpu, lo, hi);
            setg(f->dir, cpu, "performance");
        }
    }
    int fd = open(STATE ".mode", O_CREAT | O_TRUNC | O_WRONLY | O_NOFOLLOW, 0644);
    if (fd >= 0) {
        if (write(fd, m, strlen(m)) < 0) {
        }
        close(fd);
    }
    show_power(h);
    return 0;
}

static int battery(qp_hw *h) {
    char p[200], s[24];
    if (!h->battery[0])
        return fail("no battery found");
    CAT(p, "%s/status", h->battery);
    rd(p, s, sizeof s);
    CAT(p, "%s/capacity", h->battery);
    long c = rdl(p, -1);
    CAT(p, "%s/charge_full", h->battery);
    long full = rdl(p, 0);
    CAT(p, "%s/current_now", h->battery);
    long sum = 0;
    for (int i = 0; i < 8; i++) {
        sum += labs(rdl(p, 0));
        usleep(40000);
    }
    long ma = sum / 8000;
    int up = !strcmp(s, "Charging");
    long min = -1;
    if (full > 100000 && ma > 20)
        min = (long)((up ? 100 - c : c) / 100.0 * (full / 1000.0) / ma * 60);
    printf("{\"ok\":true,\"percent\":%ld,\"state\":\"%s\",\"milliamps\":%ld,\"minutes\":%ld,\"minutes_to\":\"%s\"}\n",
           c, s, ma, min, up ? "full" : "empty");
    return 0;
}

/* --- the running game. RetroArch's Select shortcuts work with no setting changed; the rest needs its command port. ---
 */
static int ra_cfg(const char *file, const char *key, char *o, size_t n) {
    FILE *f = fopen(file, "re");
    char l[512], k[96], v[256];
    *o = 0;
    if (!f)
        return -1;
    while (fgets(l, sizeof l, f))
        if (sscanf(l, "%95s = \"%255[^\"]", k, v) == 2 && !strcmp(k, key)) {
            snprintf(o, n, "%s", v);
            fclose(f);
            return 0;
        }
    fclose(f);
    return -1;
}

static int ra_code(qp_hw *h, const char *key) {
    char v[32];
    if (ra_cfg(RA "/retroarch.cfg", key, v, sizeof v) || *v < '0' || *v > '9')
        return 0;
    int want = atoi(v), i = 0;
    uint8_t k[96] = {0};
    int f = open(h->pad, O_RDONLY);
    if (f < 0)
        return 0;
    pad_bits(f, k);
    close(f);
    for (int c = 0x100; c < 767; c++)
        if (k[c / 8] >> (c % 8) & 1 && i++ == want)
            return c;
    return 0;
}

static int game(qp_hw *h, const char *c) {
    static const char *nm[] = {"save", "load", "screenshot", "quit", "menu", "fast", 0},
                      *ky[] = {"input_save_state_btn",    "input_load_state_btn",  "input_screenshot_btn",
                               "input_exit_emulator_btn", "input_menu_toggle_btn", "input_toggle_fast_forward_btn"};
    int pid;
    char core[96] = "", rom[1024] = "";
    int on = ra_game(&pid, core, sizeof core, rom, sizeof rom);
    if (!c || !strcmp(c, "status")) {
        char v[16];
        ra_cfg(RA "/retroarch.cfg", "network_cmd_enable", v, sizeof v);
        printf("{\"ok\":true,\"running\":%s,\"core\":", on ? "true" : "false");
        js(core);
        fputs(",\"game\":", stdout);
        char *s = strrchr(rom, '/');
        js(s ? s + 1 : rom);
        printf(",\"command_port\":%s,\"by_buttons\":{", !strcmp(v, "true") ? "true" : "false");
        int hk = ra_code(h, "input_enable_hotkey_btn");
        for (int i = 0; nm[i]; i++)
            printf("%s\"%s\":%s", i ? "," : "", nm[i], hk && ra_code(h, ky[i]) ? "true" : "false");
        puts("}}");
        return 0;
    }
    if (!on)
        return fail("no RetroArch game is running");
    for (int i = 0; nm[i]; i++)
        if (!strcmp(nm[i], c)) {
            int k[2] = {ra_code(h, "input_enable_hotkey_btn"), ra_code(h, ky[i])};
            if (!k[0] || !k[1])
                return fail("this shortcut is not set in RetroArch");
            return pad_send(h->pad, k, 2, 120) ? fail("could not press the shortcut") : ok();
        }
    return fail("game status | save | load | screenshot | quit | menu | fast");
}

/* --- Homelab: only the times and counts leave the state file, never its token or addresses --- */
static int homelab(void) {
    static const char *py =
        "import json,sys,time,socket,urllib.parse as u\n"
        "d=json.load(open('/roms/homelab-retro/retro-sync-state.json'));up=False\n"
        "for s in d.get('servers') or []:\n"
        " a=s if isinstance(s,str) else str(s.get('url') or s.get('base') or '');p=u.urlsplit(a if '//' in a else "
        "'//'+a)\n"
        " try:\n  socket.create_connection((p.hostname,p.port or (443 if p.scheme=='https' else "
        "80)),1.2).close();up=True;break\n"
        " except Exception: pass\n"
        "print(json.dumps({'ok':True,'paired':bool(d.get('token')),'server_online':up,'last_sync':int(d.get('last_good_"
        "time') or 0),'last_check':int(d.get('last_sync_check') or 0),'saves':len(d.get('save_versions') or {})}))";
    if (run(10, big, sizeof big, "python3", "-I", "-c", py, NULL) || !*big)
        return fail("Homelab Retro is not set up here");
    fputs(big, stdout);
    return 0;
}

static int sync_now(void) {
    if (run(120, 0, 0, "runuser", "-u", "ark", "--", "python3", "/roms/homelab-retro/retro-sync-client.py", "sync",
            NULL))
        return fail("the sync did not finish");
    return ok();
}

static void show_hw(qp_hw *h) {
    fputs("{\"ok\":true,\"model\":", stdout);
    js(h->dtname);
    fputs(",\"device\":", stdout);
    js(h->device);
    printf(",\"backlight\":\"%s\",\"pad\":\"%s\",\"pad_name\":", h->backlight, h->pad);
    js(h->pad_name);
    fputs(",\"buttons\":{", stdout);
    for (int i = 0, n = 0; i < QB_N; i++)
        if (h->code[i])
            printf("%s\"%s\":%d", n++ ? "," : "", qb_name[i], h->code[i]);
    printf("},\"volume\":\"%s\",\"output\":\"%s\",\"battery\":\"%s\",\"wifi\":\"%s\",\"cpu_groups\":%d,\"gpu\":\"%s\","
           "\"memory\":\"%s\",\"rotate\":%d",
           h->amix_vol, h->amix_path, h->battery, h->iface, h->n_cpu, h->gpu.dir, h->mem.dir, h->rotate);
    qp_screen s;
    if (!scr_open(&s, 0))
        scr_probe(&s);
    printf(",\"tv\":%s,\"screen\":\"%dx%d@%d\",\"crtc\":%u,\"layer\":%u,\"way\":\"%s\"}\n",
           s.outside ? "true" : "false", s.w, s.h, s.hz, s.crtc, s.plane, s.why);
    scr_close(&s);
}

int act_main(qp_hw *h, int n, char **a) {
    const char *c = n ? a[0] : "", *v = n > 1 ? a[1] : 0;
    if (!strcmp(c, "hw")) {
        show_hw(h);
        return 0;
    }
    if (!strcmp(c, "brightness"))
        return bright(h, v);
    if (!strcmp(c, "volume"))
        return volume(h, v);
    if (!strcmp(c, "mute"))
        return mute(h);
    if (!strcmp(c, "output"))
        return output(h, v);
    if (!strcmp(c, "wifi"))
        return wifi(n - 1, a + 1);
    if (!strcmp(c, "bt"))
        return bt(n - 1, a + 1);
    if (!strcmp(c, "shader"))
        return shader(n - 1, a + 1);
    if (!strcmp(c, "power"))
        return power(h, v);
    if (!strcmp(c, "radio") && n > 1)
        return radio(v, n > 2 ? a[2] : 0);
    if (!strcmp(c, "battery"))
        return battery(h);
    if (!strcmp(c, "game"))
        return game(h, v);
    if (!strcmp(c, "homelab"))
        return homelab();
    if (!strcmp(c, "sync"))
        return sync_now();
    return fail("hw brightness volume mute output wifi bt shader power battery game homelab sync");
}
