/* PC test of the panel without a console: test_ui FONTDIR OUTDIR W H script...  keys: U D L R A B X Y < > ; "h:R:900"
 * holds a button 900 ms; "p:name" saves a picture, "t:300" waits, "s:x:y:ms" pushes the stick, "chk:row=value" checks
 * the selected row, "hud:3" draws the numbers,
 * "bg:file.ppm" puts a picture of W x H behind the panel */
#include "ui.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static int64_t T = 1000000;
static uint32_t *buf, *scr, *back;
static int W, H, frames, sets;
static const char *out;
static char last[256];

static void ask(const char *p) {
    char f[300], t[16384];
    snprintf(f, 300, "%s/pages/%s.txt", out, p);
    for (char *q = f + strlen(out) + 7; *q; q++)
        if (*q == '/')
            *q = '_';
    FILE *h = fopen(f, "r");
    if (!h) {
        ui_fill(p, "");
        return;
    }
    size_t n = fread(t, 1, sizeof t - 1, h);
    t[n] = 0;
    fclose(h);
    ui_fill(p, t);
}

static void set(const char *p, const char *i, const char *v) {
    sets++;
    snprintf(last, 256, "%s %s=%s", p, i, v);
}

static int run(int ms) {
    int m = 0;
    while (ms > 0) {
        T += 16667;
        ms -= 16;
        m = ui_step(T);
        frames += m;
    }
    return m;
}

static void pic(const char *n) {
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++)
            scr[y * W + x] = back ? back[y * W + x] : 0xff000000 | (y < H * 58 / 100 ? 0x6fb3e8 : y < H * 66 / 100 ? 0x58a848 : 0x8a5a34);
    ui_draw(buf, W);
    int s = ui_slide();
    for (int y = 0; y < H; y++)
        for (int x = 0; x < ui_width(); x++) {
            int X = s + x;
            if (X < 0 || X >= W)
                continue;
            uint32_t a = buf[y * W + x], d = scr[y * W + X], i = 255 - (a >> 24), r = 0;
            for (int k = 0; k < 24; k += 8)
                r |= (((a >> k & 255) + (d >> k & 255) * i / 255) & 255) << k;
            scr[y * W + X] = r;
        }
    char f[300];
    snprintf(f, 300, "%s/%s.ppm", out, n);
    FILE *h = fopen(f, "wb");
    fprintf(h, "P6 %d %d 255\n", W, H);
    for (int i = 0; i < W * H; i++) {
        fputc(scr[i] >> 16, h);
        fputc(scr[i] >> 8, h);
        fputc(scr[i], h);
    }
    fclose(h);
}

int main(int n, char **a) {
    out = a[2];
    W = atoi(a[3]);
    H = atoi(a[4]);
    buf = calloc(W * H, 4);
    scr = calloc(W * H, 4);
    ui_calls c = {ask, set};
    if (ui_init(W, H, a[1], c)) {
        puts("no font");
        return 1;
    }
    ui_status s = {"14:32", "78%", 78, 0, 1, 1, 1};
    ui_status_set(&s);
    int bad = 0;
    ui_step(T);
    ui_open();
    for (int i = 5; i < n; i++) {
        char *k = a[i];
        const char *K = "UDLRABXY<>";
        char *q = k[1] ? 0 : strchr(K, *k);
        if (q) {
            ui_key(q - K, 1);
            run(50);
            ui_key(q - K, 0);
            run(350);
        } else if (!strncmp(k, "h:", 2)) {
            q = strchr(K, k[2]);
            ui_key(q - K, 1);
            run(atoi(k + 4));
            ui_key(q - K, 0);
            run(300);
        } else if (!strncmp(k, "p:", 2))
            pic(k + 2);
        else if (!strncmp(k, "bg:", 3)) {
            FILE *h = fopen(k + 3, "rb");
            int w = 0, t = 0;
            if (!h || fscanf(h, "P6 %d %d 255", &w, &t) != 2 || w != W || t != H)
                return puts("the picture has the wrong size"), 1;
            fgetc(h);
            back = back ? back : malloc(W * H * 4);
            for (int j = 0; j < W * H; j++) {
                int r = fgetc(h), g = fgetc(h), b = fgetc(h);
                back[j] = 0xff000000 | r << 16 | g << 8 | b;
            }
            fclose(h);
        }
        else if (!strncmp(k, "t:", 2))
            run(atoi(k + 2));
        else if (!strncmp(k, "s:", 2)) {
            float x, y;
            int ms;
            sscanf(k + 2, "%f:%f:%d", &x, &y, &ms);
            ui_stick(x, y);
            run(ms);
            ui_stick(0, 0);
            run(300);
        } else if (!strncmp(k, "now:", 4)) {
            int ok = !strcmp(ui_now(), k + 4);
            bad += !ok;
            printf("%s page %s (now %s)\n", ok ? "ok " : "BAD", k + 4, ui_now());
        } else if (!strncmp(k, "set:", 4)) {
            int ok = !strcmp(last, k + 4);
            bad += !ok;
            printf("%s set '%s' (last '%s', %d sent)\n", ok ? "ok " : "BAD", k + 4, last, sets);
        } else if (!strncmp(k, "look:", 5)) { /* look:theme:accent:size */
            char th[24] = "";
            int ac = 0, sz = 0;
            sscanf(k + 5, "%23[^:]:%d:%d", th, &ac, &sz);
            ui_look(th, ac, sz);
            run(300);
        } else if (!strncmp(k, "home:", 5))
            ui_homelab(atoi(k + 5));
        else if (!strcmp(k, "last"))
            printf("    last '%s', %d sent\n", last, sets);
        else if (!strcmp(k, "still")) {
            int m = run(2000);
            int f = frames;
            run(1000);
            printf("%s stands still (%d)\n", !m && frames == f ? "ok " : "BAD", m);
            bad += m || frames != f;
        } else if (!strcmp(k, "open"))
            ui_open();
        else if (!strcmp(k, "closed")) {
            int ok = !ui_is_open();
            bad += !ok;
            printf("%s closed\n", ok ? "ok " : "BAD");
        } else if (!strncmp(k, "busy:", 5)) { /* busy:line=text, or busy:line= when done */
            char id[96];
            snprintf(id, sizeof id, "%s", k + 5);
            char *e = strrchr(id, '=');
            *e = 0;
            ui_busy(ui_now(), id, e[1] ? e + 1 : 0);
            run(500);
        } else if (!strncmp(k, "say:", 4))
            ui_say(k + 4);
        else if (!strncmp(k, "goto:", 5)) {
            ui_goto(k + 5);
            run(500);
        } else if (!strncmp(k, "hud:", 4)) {
            char t[12][2][48] = {{"FPS", "40"},     {"CPU", "35% 1296 MHz 52°"}, {"GPU", "20% 400 MHz 50°"},
                                 {"RAM", "420 MB"}, {"BATT", "89% 2.9 W 4:10"},  {"", "18:27"}};
            char m[12][2][48] = {{"FPS", "40"}, {"BATT", "89% 2.9 W 4:10"}, {"", "18:27"}};
            int l = k[4] - '0', w, h;
            ui_hud_size(l, &w, &h);
            memset(buf, 0, W * H * 4);
            strcpy(l == 1 ? t[0][1] : m[11][1], "40 FPS");
            ui_hud(buf, W, l, l == 2 ? m : t, l == 1 ? 1 : l == 2 ? 3 : 6);
            char f[300];
            snprintf(f, 300, "%s/hud%d.ppm", out, l);
            FILE *o = fopen(f, "wb");
            fprintf(o, "P6 %d %d 255\n", w, h);
            for (int y = 0; y < h; y++)
                for (int x = 0; x < w; x++) {
                    uint32_t p = buf[y * W + x], i2 = 255 - (p >> 24);
                    fputc((p >> 16 & 255) + 0x6f * i2 / 255, o);
                    fputc((p >> 8 & 255) + 0xb3 * i2 / 255, o);
                    fputc((p & 255) + 0xe8 * i2 / 255, o);
                }
            fclose(o);
        } else {
            printf("BAD what is %s\n", k);
            bad++;
        }
    }
    printf("%d frames drawn, %d bad\n", frames, bad);
    return bad;
}
