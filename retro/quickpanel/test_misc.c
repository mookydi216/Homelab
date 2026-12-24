/* cc -I/usr/include/libdrm test_misc.c hw.c screen.c pad.c act.c -o test_misc -ldrm -lm    frame counter, fallback
 * choice, freeze, shortcut keys */
#include "qp.h"
#include <stdio.h>
#include <string.h>
#include <signal.h>
#include <unistd.h>
#include <sys/wait.h>
#include <sys/resource.h>
#include <xf86drm.h>
#include <xf86drmMode.h>
static int bad;

static void check(const char *n, int ok) {
    bad += !ok;
    printf("%s %s\n", ok ? "ok  " : "FAIL", n);
    fflush(stdout);
}

static char state(int p) {
    char f[64], b[256], c = 0;
    snprintf(f, 64, "/proc/%d/stat", p);
    rd(f, b, 256);
    char *q = strrchr(b, ')');
    if (q)
        c = q[2];
    return c;
}

int main(void) {
    qp_hw h;
    qp_detect(&h);
    qp_screen s;
    scr_open(&s, "frozen");
    check("no spare layer: frozen way is chosen", !s.plane && s.primary && strstr(s.why, "frozen"));
    scr_close(&s);
    int k = fork();
    if (!k) {
        for (;;)
            usleep(1000);
    }
    usleep(50000);
    freeze(k);
    usleep(50000);
    char a = state(k);
    thaw(k);
    usleep(50000);
    char b = state(k);
    check("freeze and go on (stand-in program)", a == 'T' && b != 'T');
    kill(k, 9);
    waitpid(k, 0, 0);
    scr_open(&s, 0);
    int own = scr_owner();
    char f[64], n[64];
    snprintf(f, 64, "/proc/%d/comm", own);
    rd(f, n, 64);
    printf("     picture belongs to: %s\n", n);
    check("owner found", own > 1);
    for (int want = 60; want >= 20; want -= 20) {
        uint32_t pl = s.plane;
        k = fork();
        if (!k) {
            qp_screen x, y;
            scr_open(&x, 0);
            scr_buffer(&x, 48, 48);
            scr_open(&y, 0);
            scr_buffer(&y, 48, 48);
            memset(x.px, 0x80, x.size);
            memset(y.px, 0x80, y.size);
            uint32_t h2;
            int fd;
            drmPrimeHandleToFD(y.fd, y.handle, 0, &fd);
            drmPrimeFDToHandle(x.fd, fd, &h2);
            uint32_t H[4] = {h2}, P[4] = {y.pitch}, O[4] = {0}, fb2;
            drmModeAddFB2(x.fd, 48, 48, 0x34325241, H, P, O, &fb2, 0);
            int64_t t = now_us();
            for (int i = 0; i < want * 3; i++) {
                drmModeSetPlane(x.fd, pl, x.crtc, i & 1 ? fb2 : x.fb, 0, x.w - 48, 0, 48, 48, 0, 0, 48 << 16, 48 << 16);
                t += 1000000 / want;
                int64_t w = t - now_us();
                if (w > 0)
                    usleep(w);
            }
            drmModeSetPlane(x.fd, pl, x.crtc, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0);
            _exit(0);
        }
        usleep(400000);
        struct rusage r0, r1;
        getrusage(RUSAGE_SELF, &r0);
        float fps, worst;
        scr_fps(&s, pl, 2000, &fps, &worst);
        getrusage(RUSAGE_SELF, &r1);
        waitpid(k, 0, 0);
        long us = (r1.ru_utime.tv_sec - r0.ru_utime.tv_sec + r1.ru_stime.tv_sec - r0.ru_stime.tv_sec) * 1000000L +
                  r1.ru_utime.tv_usec - r0.ru_utime.tv_usec + r1.ru_stime.tv_usec - r0.ru_stime.tv_usec;
        printf("     drawn %d per second, measured %.1f, longest gap %.0f ms, cost %.2f%% of one core\n", want, fps,
               worst, us / 20000.0);
        check("frame counter within 2", fps > want - 2 && fps < want + 2);
    }
    scr_close(&s);
    qp_pad p = {0};
    p.hold_ms = 400;
    check("default Select+X found on this pad", !pad_open(&p, h.pad) && !pad_combo(&p, &h, "Select+X") && p.n == 2);
    check("combo of 4 refused", pad_combo(&p, &h, "Select+X+A+B") != 0);
    if (!pad_wait(&p, 300)) {
        int g = pad_take(&p, 0);
        usleep(30000);
        check("real pad taken and given back", !g && !pad_give(&p));
    }
    close(p.fd);
    printf("%s\n", bad ? "FAILED" : "all good");
    return bad;
}
