/* what the panel tells the frame rate lock (lock.c), in one small file in memory */
#ifndef LOCK_H
#define LOCK_H
#include <stdint.h>
#define LOCK_FILE "/dev/shm/quickpanel.lock"
#define LOCK_MAGIC 0x51504c31

typedef struct {
    uint32_t magic;
    int32_t fps;  /* 0 = no lock */
    int32_t tear; /* 1 = do not wait for the screen (V-sync off) */
} qp_lock;
/* "load" or "save" of RetroArch goes to this file instead of the slot it is at, for a few seconds (page.c, slot_do) */
#define SLOT_FILE "/dev/shm/quickpanel.slot"
#endif
