/* a pretend game: shows a picture as fast as it can through the same calls */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <time.h>
#include <sys/ioctl.h>
#include <unistd.h>
#include <fcntl.h>
#include "lock.h"

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}

static void set(int fps) {
    qp_lock l = {LOCK_MAGIC, fps};
    int f = open(LOCK_FILE, O_CREAT | O_RDWR, 0644);
    if (pwrite(f, &l, sizeof l, 0) < 0)
        exit(2);
    close(f);
}

static double run(unsigned long req, double sec, int cost_us) {
    uint32_t arg[64] = {1, 2, 3};
    if ((req & 0xff) == 0xbc)
        arg[0] = 0;
    double a = now();
    int n = 0;
    while (now() - a < sec) {
        usleep(cost_us);
        ioctl(-1, req, arg);
        n++;
    }
    return n / (now() - a);
}

int main(void) {
    unsigned long flip = _IOWR('d', 0xB0, char[24]), at = _IOWR('d', 0xBC, char[56]);
    set(0);
    printf("no lock      %.0f\n", run(flip, 1.2, 8000));
    int bad = 0;
    int w[] = {30, 40, 50, 60};
    for (int i = 0; i < 4; i++) {
        set(w[i]);
        double f = run(i & 1 ? at : flip, 1.5, 8000);
        printf("lock %d      %.2f\n", w[i], f);
        bad |= f > w[i] + .8 || f < w[i] - 1.2;
    }
    set(40);
    double s = run(flip, 1.5, 40000);
    printf("slow game, lock 40: %.1f (about 24)\n", s);
    bad |= s < 22;
    set(0);
    double o = run(flip, 1, 8000);
    printf("lock off again %.0f\n", o);
    bad |= o < 90;
    set(40);
    uint32_t t[64] = {0x100};
    double a = now();
    for (int i = 0; i < 200; i++)
        ioctl(-1, at, t);
    printf("test-only calls wait %.3f s\n", now() - a);
    bad |= now() - a > .05;
    puts(bad ? "LOCK BAD" : "lock ok");
    return bad;
}
