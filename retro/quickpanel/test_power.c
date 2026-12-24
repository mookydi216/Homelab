/* PC test of the clocks and of auto power, on pretend speed files with the R36H's own steps. The pretend game makes as
 * many pictures as its slowest part allows, and never more than the frame rate lock lets through. */
#define main qp_main
#include "main.c"
#undef main
#include <assert.h>

static const int LIM[] = {30, 40, 50, 60};

static qp_freq *part(int i) {
    return i == 0 ? &H.cpu[0] : i == 1 ? &H.gpu : &H.mem;
}

static const char *const LO[] = {"scaling_min_freq", "min_freq", "min_freq"};
static const char *const HI[] = {"scaling_max_freq", "max_freq", "max_freq"};

static void put_file(const char *dir, const char *n, long v) {
    char p[300];
    CAT(p, "%s/%s", dir, n);
    FILE *f = fopen(p, "w");
    fprintf(f, "%ld", v);
    fclose(f);
}

static long top_of(int i) {
    char p[300];
    CAT(p, "%s/%s", part(i)->dir, HI[i]);
    return rdl(p, 0);
}

static long low_of(int i) {
    char p[300];
    CAT(p, "%s/%s", part(i)->dir, LO[i]);
    return rdl(p, 0);
}

static void make(int i, const long *steps, int n, long normal) {
    qp_freq *f = part(i);
    strcpy(f->dir, "/tmp/qpXXXXXX");
    assert(mkdtemp(f->dir));
    f->n = n;
    memcpy(f->avail, steps, n * sizeof *steps);
    f->min = steps[0];
    f->max = normal;
    put_file(f->dir, LO[i], f->min);
    put_file(f->dir, HI[i], f->max);
}

typedef struct {
    const char *name;
    float full;     /* pictures a second with enough power */
    long need[3];   /* what it needs of each part for that */
    int target, ra; /* wanted rate, and is it an emulator */
} game;

static float rate_of(const game *g) {
    float f = g->full;
    for (int i = 0; i < 3; i++)
        if (g->need[i] && top_of(i) < g->need[i] && g->full * top_of(i) / g->need[i] < f)
            f = g->full * top_of(i) / g->need[i];
    if (!g->ra && f > LIM[g->target])
        f = LIM[g->target]; /* lock.c does this */
    return f;
}

static void play(const game *g, int seconds, long *last, int *slow, int *moves) {
    static int64_t clock_ = 1000000;
    float cap = g->ra ? 1000 : LIM[g->target], want = g->full < cap ? g->full : cap;
    long was[3] = {0, 0, 0};
    *slow = *moves = 0;
    for (int t = 0; t < seconds; t++) {
        float v = rate_of(g);
        clock_ += 1000000;
        auto_tick(v);
        if (t < seconds / 2)
            continue;
        *slow += v < want - 1.6f;
        for (int i = 0; i < 3; i++) {
            *moves += was[i] && was[i] != top_of(i);
            was[i] = top_of(i);
        }
    }
    for (int i = 0; i < 3; i++)
        last[i] = top_of(i);
}

int main(void) {
    setvbuf(stdout, 0, _IONBF, 0);
    static const long cpu[] = {1008000, 1200000, 1248000, 1296000, 1512000}, gpu[] = {400000000, 480000000, 520000000},
                      mem[] = {528000000, 666000000, 786000000};
    H.n_cpu = 1;
    make(0, cpu, 5, 1296000);
    make(1, gpu, 3, 480000000);
    make(2, mem, 3, 786000000);

    K.want = (qp_want){.cpu = 3};
    set_power();
    assert(top_of(0) == 1296000 && top_of(1) == 480000000); /* nothing asked: nothing touched */
    K.want.cpu = 0;
    set_power();
    assert(top_of(0) == 1008000);
    K.want.cpu = 3;
    K.want.cpuman = 1;
    K.want.cpuclk = 1200;
    set_power();
    printf("manual clock %ld to %ld\n", low_of(0), top_of(0));
    assert(low_of(0) == 1200000 && top_of(0) == 1200000);
    K.want.cpuman = 0;
    set_power();
    assert(low_of(0) == 1008000 && top_of(0) == 1296000); /* the console's own highest speed, not 1512 */
    K.want.over = 1;
    set_power();
    printf("overclocked  %ld, %ld\n", top_of(0), top_of(1));
    assert(top_of(0) == 1512000 && top_of(1) == 520000000);
    K.want.over = 0;
    set_power();
    assert(top_of(0) == 1296000 && top_of(1) == 480000000);

    /* extra speeds in the startup file: only with overclocking, also for a fixed clock, and gone again after it */
    H.cpu[0].extra[0] = 1560000;
    H.cpu[0].extra[1] = 1608000;
    H.cpu[0].n_extra = 2;
    H.gpu.extra[0] = 600000000;
    H.gpu.n_extra = 1;
    set_power();
    assert(top_of(0) == 1296000 && top_of(1) == 480000000);
    K.want.cpuman = 1;
    K.want.cpuclk = 1608;
    set_power();
    assert(top_of(0) == 1512000);
    K.want.over = 1;
    set_power();
    assert(top_of(0) == 1608000 && low_of(0) == 1608000 && top_of(1) == 600000000);
    K.want.cpuman = 0;
    set_power();
    set_power();
    assert(top_of(0) == 1608000 && H.cpu[0].n == 7);
    K.want.over = 0;
    set_power();
    printf("extra speeds off again %ld, %ld\n", top_of(0), top_of(1));
    assert(top_of(0) == 1296000 && top_of(1) == 480000000 && H.cpu[0].n == 5 && H.gpu.n == 3);
    H.cpu[0].n_extra = H.gpu.n_extra = 0;

    static const game G[] = {
        {"light, 40 wanted", 77, {500000, 100000000, 300000000}, 1, 0},
        {"needs processor", 77, {1870000, 300000000, 300000000}, 2, 0},
        {"needs graphics", 60, {900000, 480000000, 600000000}, 3, 0},
        {"needs everything", 60, {1296000, 480000000, 786000000}, 3, 0},
        {"too heavy", 45, {2000000, 480000000, 786000000}, 3, 0},
        {"emulator at 60", 60, {1100000, 300000000, 300000000}, 1, 1},
    };
    for (unsigned i = 0; i < sizeof G / sizeof *G; i++) {
        const game *g = &G[i];
        long last[3];
        int slow, moves;
        K.autop = 1;
        K.lock = 1;
        K.fps = LIM[g->target];
        playing_ra = g->ra;
        auto_reset(""); /* no name: nothing is saved */
        strcpy(A.game, "x");
        set_power();
        play(g, 600, last, &slow, &moves);
        printf("%-17s %.0f fps with %ld / %ld / %ld MHz, %d of 300 s too slow, %d changes\n", g->name, rate_of(g),
               last[0] / 1000, last[1] / 1000000, last[2] / 1000000, slow, moves);
        if (i == 0)
            assert(last[0] == 1008000 && last[1] == 400000000 && last[2] == 528000000);
        if (i != 4)
            assert(slow <= 8);
    }
    /* a slow loading screen first, then a game that needs a lot */
    game load = {"loading", 30, {0, 0, 0}, 3, 0}, heavy = {"after it", 60, {1200000, 480000000, 600000000}, 3, 0};
    long last[3];
    int slow, moves;
    playing_ra = 0;
    K.fps = 60;
    auto_reset("");
    strcpy(A.game, "x");
    play(&load, 60, last, &slow, &moves);
    play(&heavy, 60, last, &slow, &moves);
    printf("after loading     %ld / %ld MHz, %d of 30 s too slow\n", last[0] / 1000, last[1] / 1000000, slow);
    assert(slow <= 8 && last[0] >= 1200000 && last[1] >= 480000000);
    auto_tick(0);
    auto_tick(-1);
    assert(top_of(0) == last[0]);
    K.autop = 0;
    *A.game = 0;
    set_power();
    assert(top_of(0) == 1296000 && top_of(1) == 480000000 && top_of(2) == 786000000);
    /* the power limit: a pretend console whose use follows the clocks, 1 W of it for the screen */
    static const int tenths[] = TDP_STEPS;
    K.autop = 0;
    *A.game = 0;
    K.tdp = 1;
    for (int s = 1; s < 7; s++) {
        K.tdpw = s;
        memset(&PL, 0, sizeof PL);
        set_power();
        long mw = 0, sum = 0;
        int over = 0;
        for (int i = 0; i < 900; i++) {
            mw = 1000 + top_of(0) / 1000 + top_of(1) / 1000000 + top_of(2) / 2000000; /* 2672 to 3169 mW */
            limit_tick(mw, 0);
            if (i > 300) {
                sum += mw;
                over += mw > tenths[s] * 100;
            }
        }
        printf("limit %.1f W: uses %ld mW, %d of 599 s above it\n", tenths[s] / 10.f, sum / 599, over);
        assert(tenths[s] < 27 ? mw < 2700 : over < 30);
    }
    limit_tick(9000, 1); /* charging: nothing to go by */
    K.tdp = 0;
    set_power();
    assert(top_of(0) == 1296000 && top_of(1) == 480000000 && top_of(2) == 786000000);
    puts("power ok");
    return 0;
}
