#ifndef CONF_H
#define CONF_H
#include "qp.h"
#define COMBO "START+X" /* opens the panel, unless other buttons were chosen */
#define QPDIR "/home/ark/quickpanel"
#define PLUGINS QPDIR "/plugins"
#define CONF "/home/ark/.config/quickpanel/conf"
#define NOTES "/home/ark/.config/quickpanel/notes"
int conf_get(const char *file, const char *key, char *o, size_t n);
int conf_put(const char *file, const char *key, const char *val);
int now_playing(char *name, size_t n, int *pid, int *ra);
void game_conf(const char *name, char *o, size_t n);
#define SERVER "/dev/shm/quickpanel.server" /* "address<tab>name" of a Homelab seen on this Wi-Fi */
#define BANNER "/dev/shm/quickpanel.banner"
void note_add(const char *title, const char *text);
void power_remember(qp_hw *h);

/* the steps of the power limit, in tenths of a watt */
#define TDP_NAMES "1.5,2,2.5,3,3.5,4,5"
#define TDP_STEPS {15, 20, 25, 30, 35, 40, 50}

#define QP_PARTS 3 /* processor, graphics, memory */

typedef struct {
    int cpu;            /* limit: 0 low, 1 mid, 2 high, 3 full */
    int cpuman, cpuclk; /* one fixed speed, in MHz */
    int gpuman, gpu;    /* the same for the graphics chip: which of its last six steps */
    int over;           /* also the speeds the console does not use by itself */
} qp_want;

/* The extra speeds that speeds.py put into the startup file */
#define NOTE_SPEEDS "/etc/quickpanel-speeds"
void power_extras(qp_hw *h, int over); /* they count as speeds only while overclocking is on */
void fast_mark(const qp_hw *h, int on);
int fast_check(void);
void power_tops(const qp_hw *h, int over, int top[QP_PARTS]);
void power_apply(qp_hw *h, const qp_want *w, const int *cap);
void lock_set(int fps, int tear);
#define FPS_MIN 10 /* the frame limit goes from here to 60 in steps of 5 */
void old_rate(const char *file);
int radio_was_cut(const char *type);
int radio_on(const char *type);
int radio_check(void);
void state_pictures(void);
int sound_step(qp_hw *h, int follow);
unsigned sound_sign(void);
void used_add(const char *name, long sec, long mwh);
int page_cli(qp_hw *h, int n, char **a);
#endif
