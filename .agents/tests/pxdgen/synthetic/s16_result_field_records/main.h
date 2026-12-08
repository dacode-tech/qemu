/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S16_MAIN_H
#define S16_MAIN_H
#include "ext.h"
/*
 * qemu:U90: the U87 parameter shape at the other main-header declarator
 * sites.  A function result, a struct field and a variable name a record
 * with no definition anywhere, declared only in ext.h; each needs the
 * opaque forward (Forward_Decl 0.7) a parameter gets.  Holder is
 * typedef'd only so the C stub can name it: a bare `struct Holder {...}`
 * renders as `ctypedef struct Holder`, a separate defect (qemu:U92).
 */
struct Ret *get_ret(void);
typedef struct Holder {
    struct Fld *f;
} Holder;
extern struct VUndef *gvar;
#endif
