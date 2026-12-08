/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S17_MAIN_H
#define S17_MAIN_H
#include "other.h"
/*
 * qemu:U84: main-header typedefs naming, under another name, a record
 * with no definition anywhere, declared only in other.h: a renaming
 * (Bar), a pointer (PTp) and a function pointer's result (FnRet).  Each
 * record needs the opaque forward (Forward_Decl 0.5) the same-named
 * typedef gets (F2).  FP, the function pointer's parameter, already gets
 * the declarator forward (Forward_Decl 0.7).
 */
typedef struct Foo Bar;
typedef struct PT *PTp;
typedef struct FR *(*FnRet)(struct FP *p);
void use(Bar *b, PTp p, FnRet f);
#endif
