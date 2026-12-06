/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S01_OBJ_H
#define S01_OBJ_H
#include "types.h"
/* Mirrors qom/object.h: the definition of the typedef'd tag. */
struct Obj {
    int refcount;
    Obj *parent;
};
Obj *obj_new(void);
void obj_unref(Obj *obj);
#endif
