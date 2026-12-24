/* the film file of clip.c: made from drawn pictures, checked by ffprobe (see the command at the end) */
#include "clip.c"
void note_add(const char *a, const char *b) { (void)a, (void)b; }
int main(int n, char **a) {
    W = 320, H = 240;
    uint8_t *rgb = malloc(W * H * 3);
    int64_t t0 = now_us(), used = 0;
    for (int i = 0; i < 700; i++) { /* more than fit: only the last ones stay */
        for (int y = 0; y < H; y++)
            for (int x = 0; x < W; x++) {
                uint8_t *p = rgb + (y * W + x) * 3;
                p[0] = x + i, p[1] = y * (x >> 4 & 1), p[2] = (x - i % W) * (x - i % W) + (y - 120) * (y - 120) < 900 ? 255 : 30;
            }
        pic *p = &ring[at];
        p->n = 0;
        p->t = i * 66667LL;
        stbi_write_jpg_to_func(put, p, W, H, 3, rgb, 70);
        used += p->n;
        at = (at + 1) % FRAMES;
        have += have < FRAMES;
    }
    printf("%d pictures kept, %lld KB each, %.1f ms each\n", have, (long long)used / 700 / 1024, (now_us() - t0) / 700e3);
    return film(n > 1 ? a[1] : "/tmp/clip.avi");
}
