/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S18_MAIN_H
#define S18_MAIN_H
/*
 * qemu:U60: Foo is defined by a main-header top-level typedef; other.h,
 * outside the collector scope (file mode), renames it (Bar).  Bar is
 * forwarded (Forward_Decl 2), but Foo, a child of the namespace, must
 * not be forwarded again as its underlying alias (Forward_Decl 2.2).
 */
typedef struct Foo { int x; } Foo;
#include "other.h"
void use(Bar *b);
#endif
