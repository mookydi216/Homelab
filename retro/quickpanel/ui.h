/* The panel's looks and movement, nothing about the hardware. main.c feeds it buttons and page text and shows its
 * picture. A page is plain text, one row a line, tab between parts (plugins print exactly the same): H title small
 * heading            I label right note          a line that only tells something S id label 0-100 icon note   slider
 * W id label 0/1 note         switch T id label index a,b,c note  slider with named steps  C id label index a,b,c note
 * choice A id label right note        something to do          G page label right note     opens another page B page
 * label icon right      big button to a page     K id label right note       asks for text, then does it
 * V id label right note picture      something to do, with a small picture (a file of UI_PIC_W x UI_PIC_H x 4 bytes) */
#ifndef UI_H
#define UI_H
#include <stdint.h>
#include <stddef.h>
#define UI_ROWS 96
#define UI_PAGES 40
#define UI_TABS 8
#define UI_PIC_W 128 /* the small pictures of V lines */
#define UI_PIC_H 96

typedef struct {
    char k, id[96], name[100], val[72], note[200], icon[8], pic[64];
    int v, n;
    char opt[12][28];
    float av;
    int y, h;
} ui_row;

typedef struct {
    char id[96], title[64], text[16384];
    ui_row r[UI_ROWS];
    int n, sel;
    float off, offw;
    int loaded;
    int64_t asked;
} ui_page;

typedef struct {
    char time[8], bat[8];
    int pct, charging, ear, wifi, news;
} ui_status;

enum { UK_UP, UK_DOWN, UK_LEFT, UK_RIGHT, UK_A, UK_B, UK_X, UK_Y, UK_L, UK_R, UK_N };

/* what the panel wants from main.c */
typedef struct {
    void (*ask)(const char *page);
    void (*set)(const char *page, const char *id, const char *val);
} ui_calls;

int ui_init(int w, int h, const char *fontdir, ui_calls c);
void ui_open(void);
void ui_shut(void);
int ui_is_open(void); /* starts the slide in / out */
void ui_key(int k, int down);
void ui_stick(float x, float y);                  /* stick: -1..1 */
void ui_fill(const char *page, const char *text); /* page text arrived */
void ui_say(const char *msg);
void ui_busy(const char *page, const char *id, const char *what); /* this line is being done; what NULL = finished */
void ui_goto(const char *page);
void ui_reload(void);
const char *ui_now(void);
void ui_status_set(const ui_status *s);
void ui_homelab(int on); /* the Homelab icon: hidden until there is a server */
void ui_look(const char *theme, int accent, int size);
int ui_step(int64_t now); /* 1 = something moves: draw again */
int ui_slide(void);       /* panel's left edge in pixels of the screen */
int ui_width(void);
int ui_busy_input(void);
void ui_draw(uint32_t *px, int pitch);       /* the panel, ui_width() wide, whole height, premultiplied */
void ui_hud_size(int level, int *w, int *h); /* 0 a message, 1 the frame rate, 2 and 3 a bar along the top */
void ui_hud(uint32_t *px, int pitch, int level, char lines[][2][48], int n);
#endif
