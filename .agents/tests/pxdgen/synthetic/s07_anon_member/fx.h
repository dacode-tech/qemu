/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S07_FX_H
#define S07_FX_H
/* C11 anonymous members: ai/af/x/y belong to FxS directly. */
typedef struct FxS {
    int kind;
    union {
        int ai;
        float af;
    };
    struct {
        int x;
        int y;
    };
} FxS;
void fx_set(FxS *s, int v);
#endif
