#ifndef KLANGPULT_FX_SHARED_H
#define KLANGPULT_FX_SHARED_H

#include <stdatomic.h>
#include <stdint.h>

#define FX_SIDES 2
#define FX_FRAMES 16384
#define FX_BLOCKS 3
#define FX_ERROR_SIZE 256

enum FxStatus { FX_STARTING, FX_RUNNING, FX_FAILED };
enum FxBlockState { FX_EMPTY, FX_READY, FX_PROCESSING, FX_DONE };

typedef struct {
    atomic_uint state;
    uint32_t sequence;
    uint32_t frames;
    uint32_t rate;
    /* VST3 processors can perform aligned SIMD loads from host buffers. */
    _Alignas(64) float input[FX_SIDES][FX_FRAMES];
    _Alignas(64) float output[FX_SIDES][FX_FRAMES];
} FxBlock;

typedef struct {
    atomic_uint status;
    atomic_uint show_editor;
    atomic_uint save_request;
    atomic_uint save_complete;
    char error[FX_ERROR_SIZE];
    uint32_t next_sequence; /* Written only by the mixer's audio thread. */
    FxBlock blocks[FX_BLOCKS];
} FxShared;

_Static_assert(ATOMIC_INT_LOCK_FREE == 2 && sizeof(atomic_uint) == 4, "FX exchange requires 32-bit atomics");
_Static_assert(FX_STARTING == 0 && FX_EMPTY == 0, "A new exchange must be zero-initialized");

#endif
