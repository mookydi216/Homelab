/* QuickPanel engine (2026-12-23): everything under the panel except its looks. dArkOS handhelds, nothing hardcoded per
 * model. hw.c finds the hardware, screen.c the spare display layer, pad.c the open buttons, act.c the actions. */
#ifndef QP_H
#define QP_H
#include <stdint.h>
#include <stddef.h>
#define QP_KEYS 3

enum {
    QB_A,
    QB_B,
    QB_X,
    QB_Y,
    QB_UP,
    QB_DOWN,
    QB_LEFT,
    QB_RIGHT,
    QB_L1,
    QB_R1,
    QB_L2,
    QB_R2,
    QB_L3,
    QB_R3,
    QB_SELECT,
    QB_START,
    QB_FN,
    QB_N
};

extern const char *qb_name[QB_N];

typedef struct {
    char dir[160], gov[24];
    long cur, min, max, avail[24];
    int n;
    long extra[4]; /* speeds.py put these in: not among the others, unless overclocking is on (power_extras) */
    int n_extra;
} qp_freq;

typedef struct {
    char backlight[160];
    int bl_max;
    char pad[64], pad_name[80];
    int code[QB_N]; /* 0 = this pad has no such button */
    char amix_vol[48], amix_path[48], paths[8][24];
    int n_paths;
    char battery[160], iface[24], dtname[96], device[32];
    qp_freq cpu[4], gpu, mem;
    int n_cpu, cores;
    int rotate; /* quarter turns the panel needs (fbcon=rotate) */
} qp_hw;

void qp_detect(qp_hw *h);
int rd(const char *p, char *b, size_t n); /* first line of a small file; -1 when missing */
long rdl(const char *p, long none);
int radio_block(const char *type, int block); /* how many were switched */
int wr(const char *p, const char *v);         /* 0 ok, -errno */

typedef struct {
    int ci, outside, n_cand;
    uint32_t cand[12]; /* outside = a TV on HDMI: never turned */
    int fd;
    uint32_t crtc, plane, primary;
    int w, h, hz; /* plane 0 = no spare layer: frozen full screen */
    uint32_t fb, handle, pitch;
    uint32_t *px;
    size_t size;
    int pw, ph;
    int frozen, shown;
    uint32_t old_fb;
    int old_w, old_h;
    char why[96];
} qp_screen;

int scr_open(qp_screen *s, const char *force); /* force: NULL or "frozen" */
int scr_probe(qp_screen *s); /* try the spare layers for real, keep the first that works; 1 = found one */
int scr_busy(qp_screen *s);  /* a game has taken our layer */
int scr_moved(qp_screen *s); /* the picture went to another screen or size (HDMI plugged in or out) */
int scr_buffer(qp_screen *s, int w, int h); /* premultiplied ARGB pixels in s->px */
int scr_show(qp_screen *s, int x, int y);
int scr_hide(qp_screen *s);
void scr_close(qp_screen *s);

typedef struct {
    uint32_t fb, handle, pitch;
    uint32_t *px;
    size_t size;
    int w, h;
} qp_surf; /* a picture; two of them = no flicker */

int surf_make(qp_screen *s, qp_surf *b, int w, int h);
void surf_free(qp_screen *s, qp_surf *b);
int surf_show(qp_screen *s, qp_surf *b, int x, int y);
int scr_vsync(qp_screen *s);
extern volatile int scr_halt;   /* 1 = scr_fps gives up at the next picture */
int scr_owner_at(int *fd);      /* the program with the screen, and which of its files that is */
int scr_owned(int pid, int fd); /* does it still have the screen? */
int scr_colour(qp_screen *s, const char *name, int v);
int scr_night(qp_screen *s, int strength);
int scr_owner(void); /* pid of the program that owns the picture, 0 = unknown */
int scr_fps(qp_screen *s, uint32_t plane, int ms, float *fps, float *worst_ms);
int freeze(int pid);
int thaw(int pid);

typedef struct {
    int fd;
    int combo[QP_KEYS], n, hold_ms;
    int grabbed;
    uint8_t down[96];
    int64_t since;
    int armed;
} qp_pad;

int pad_open(qp_pad *p, const char *dev);
int pad_combo(qp_pad *p, const qp_hw *h, const char *text); /* "SELECT+X", up to 3, or raw key numbers */
int pad_wait(qp_pad *p, int timeout_ms); /* 1 = combo held long enough, 0 = time out, <0 = pad gone */
int pad_take(qp_pad *p, int undo);       /* undo: a button to press once more if it is part of what is held */
int pad_give(qp_pad *p);                 /* only the panel gets the buttons between these */
int pad_next(qp_pad *p, int timeout_ms, int *code, int *val);
int pad_event(qp_pad *p, int *type, int *code, int *val);
int pad_abs(qp_pad *p, int axis, int *lo, int *mid, int *hi);
int pad_bits(int fd, uint8_t *k);
int pad_send(const char *dev, const int *codes, int n, int ms);
int64_t now_us(void);
int act_main(qp_hw *h, int argc, char **argv); /* one action; prints one JSON line */
#endif
