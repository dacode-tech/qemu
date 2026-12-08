/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S15_MAIN_H
#define S15_MAIN_H
#include "sibling.h"
/*
 * Directory mode (-r -w): sibling.h is a parsed non-main header, so the
 * U54 forward typedef closure does not fire for SibCallback (qemu:U85).
 * main_take_external is the U87 shape: a main-header parameter to a
 * record declared, undefined, only in the sibling.
 */
void main_set_callback(SibCallback cb);
void main_take_external(struct SibExternal *ext);
void main_use_record(SibRecord *rec);
#endif
