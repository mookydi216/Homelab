#include "qp.h"
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <linux/input.h>
#define ON(p, c) ((p)->down[(c) / 8] >> ((c) % 8) & 1)

static void put(int fd, int type, int code, int val) {
    struct input_event e[2] = {{.type = type, .code = code, .value = val}, {.type = EV_SYN}};
    if (write(fd, e, sizeof e) < 0) {
    }
}

int pad_open(qp_pad *p, const char *dev) {
    int hold = p->hold_ms;
    p->fd = open(dev, O_RDWR | O_CLOEXEC | O_NONBLOCK);
    p->grabbed = p->armed = 0;
    p->hold_ms = hold ? hold : 400;
    memset(p->down, 0, 96);
    if (p->fd < 0)
        return -errno;
    ioctl(p->fd, EVIOCGKEY(96), p->down);
    return 0;
}

int pad_combo(qp_pad *p, const qp_hw *h, const char *text) {
    char b[96];
    strncpy(b, text, 95);
    b[95] = 0;
    int c[QP_KEYS], n = 0;
    for (char *t = strtok(b, "+ "); t; t = strtok(0, "+ ")) {
        int k = 0;
        if (*t >= '0' && *t <= '9')
            k = atoi(t);
        else
            for (int i = 0; i < QB_N; i++)
                if (!strcasecmp(t, qb_name[i]))
                    k = h->code[i];
        if (k <= 0 || k >= KEY_MAX || n == QP_KEYS)
            return -EINVAL;
        for (int i = 0; i < n; i++)
            if (c[i] == k)
                return -EINVAL;
        c[n++] = k;
    }
    if (!n)
        return -EINVAL;
    memcpy(p->combo, c, sizeof c);
    p->n = n;
    return 0;
}

/* only the combo, nothing else: Select + X + another button stays the game's own shortcut */
static int held(qp_pad *p) {
    int all = 1, n = 0;
    for (int i = 0; i < p->n; i++)
        all &= ON(p, p->combo[i]);
    for (int i = 0; i < 96; i++)
        n += __builtin_popcount(p->down[i]);
    return all && n == p->n;
}

static int feed(qp_pad *p) {
    struct input_event e[16];
    ssize_t r;
    while ((r = read(p->fd, e, sizeof e)) > 0)
        for (size_t i = 0; i < r / sizeof *e; i++) {
            if (e[i].type == EV_SYN && e[i].code == SYN_DROPPED)
                ioctl(p->fd, EVIOCGKEY(96), p->down);
            if (e[i].type == EV_KEY && e[i].code < 768) {
                if (e[i].value)
                    p->down[e[i].code / 8] |= 1 << e[i].code % 8;
                else
                    p->down[e[i].code / 8] &= ~(1 << e[i].code % 8);
            }
        }
    return r < 0 && errno != EAGAIN ? -errno : 0;
}

int pad_wait(qp_pad *p, int timeout) {
    if (!p->armed && feed(p) >= 0)
        ioctl(p->fd, EVIOCGKEY(96),
              p->down); /* a release seen by somebody else only (they had grabbed the pad) must not block the combo */
    int64_t end = timeout < 0 ? 0 : now_us() + timeout * 1000LL;
    for (;;) {
        int64_t n = now_us();
        int w = -1;
        if (held(p)) {
            if (!p->armed) {
                p->armed = 1;
                p->since = n;
            }
            int64_t left = p->since + p->hold_ms * 1000LL - n;
            if (left <= 0 && p->armed == 1) {
                p->armed = 2;
                return 1;
            }
            if (p->armed == 1)
                w = left / 1000 + 1;
        } else
            p->armed = 0;
        if (end) {
            int e = (end - n) / 1000;
            if (e <= 0)
                return 0;
            if (w < 0 || e < w)
                w = e;
        }
        struct pollfd f = {p->fd, POLLIN, 0};
        if (poll(&f, 1, w) < 0 && errno != EINTR)
            return -errno;
        if (f.revents & (POLLERR | POLLHUP))
            return -ENODEV;
        int r = feed(p);
        if (r < 0)
            return r;
    }
}

int pad_take(
    qp_pad *p,
    int undo) { /* the game must not think the combo is still held: tell it the buttons went up, then take the pad */
    uint8_t k[96] = {0};
    ioctl(p->fd, EVIOCGKEY(96), k);
    for (int c = 0; c < 768; c++)
        if (k[c / 8] >> (c % 8) & 1)
            put(p->fd, EV_KEY, c, 0);
    /* only when it really is down: opened by a menu or an app instead, one more press would ask for the panel again */
    if (undo > 0 && k[undo / 8] >> (undo % 8) & 1) {
        usleep(30000);
        put(p->fd, EV_KEY, undo, 1);
        usleep(40000);
        put(p->fd, EV_KEY, undo, 0);
    }
    if (ioctl(p->fd, EVIOCGRAB, 1))
        return -errno;
    p->grabbed = 1;
    feed(p);
    return 0;
}

int pad_give(qp_pad *p) {
    if (!p->grabbed)
        return 0;
    uint8_t k[96]; /* wait for the closing button to come up, so the game never sees it */
    for (int i = 0; i < 100; i++) {
        int any = 0;
        memset(k, 0, 96);
        ioctl(p->fd, EVIOCGKEY(96), k);
        for (int j = 0; j < 96; j++)
            any |= k[j];
        if (!any)
            break;
        usleep(10000);
    }
    p->grabbed = 0;
    p->armed = 0;
    int r = ioctl(p->fd, EVIOCGRAB, 0) ? -errno : 0;
    feed(p);
    memset(p->down, 0, 96);
    ioctl(p->fd, EVIOCGKEY(96), p->down);
    return r;
}

int pad_next(qp_pad *p, int timeout, int *code, int *val) {
    int64_t end = now_us() + timeout * 1000LL;
    for (;;) {
        struct input_event e;
        while (read(p->fd, &e, sizeof e) == sizeof e)
            if (e.type == EV_KEY) {
                *code = e.code;
                *val = e.value;
                return 1;
            }
        int w = (end - now_us()) / 1000;
        if (w <= 0)
            return 0;
        struct pollfd f = {p->fd, POLLIN, 0};
        poll(&f, 1, w);
        if (f.revents & (POLLERR | POLLHUP))
            return -ENODEV;
    }
}

/* press buttons for the running game (RetroArch's own Select shortcuts need no setting changed) */
int pad_send(const char *dev, const int *c, int n, int ms) {
    int f = open(dev, O_RDWR | O_CLOEXEC);
    if (f < 0)
        return -errno;
    for (int i = 0; i < n; i++) {
        put(f, EV_KEY, c[i], 1);
        usleep(40000);
    }
    usleep(ms * 1000);
    for (int i = n; i--;) {
        put(f, EV_KEY, c[i], 0);
        usleep(20000);
    }
    close(f);
    return 0;
}

int pad_bits(int fd, uint8_t *k) {
    return ioctl(fd, EVIOCGBIT(EV_KEY, 96), k);
}

/* one event without waiting: 1 = got it. Sticks and hats come through as they are; main.c makes sense of them. */
int pad_event(qp_pad *p, int *type, int *code, int *val) {
    struct input_event e;
    while (read(p->fd, &e, sizeof e) == sizeof e) {
        if (e.type == EV_KEY && e.code < 768) {
            if (e.value)
                p->down[e.code / 8] |= 1 << e.code % 8;
            else
                p->down[e.code / 8] &= ~(1 << e.code % 8);
        }
        if (e.type == EV_KEY || e.type == EV_ABS) {
            *type = e.type;
            *code = e.code;
            *val = e.value;
            return 1;
        }
    }
    return errno == EAGAIN || errno == EINTR ? 0 : -errno;
}

int pad_abs(qp_pad *p, int axis, int *lo, int *mid, int *hi) {
    struct input_absinfo a;
    if (ioctl(p->fd, EVIOCGABS(axis), &a) || a.maximum <= a.minimum)
        return -1;
    *lo = a.minimum;
    *hi = a.maximum;
    *mid = a.minimum < 0 ? 0 : (a.minimum + a.maximum) / 2;
    return 0;
}
