#ifndef CLIP_H
#define CLIP_H
#include "qp.h"
#define CLIP_SECONDS 30
#define CLIPS "/roms/clips"
#define CLIP_PID "/dev/shm/quickpanel.clip"   /* the recorder that runs now */
#define CLIP_NOT "/dev/shm/quickpanel.noclip" /* this console's screen cannot be read */
int clip_main(qp_hw *h, const char *game);
#endif
