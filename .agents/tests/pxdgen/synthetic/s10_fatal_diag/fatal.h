/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S10_FATAL_H
#define S10_FATAL_H
/* A fatal clang diagnostic must fail the run (contract 8). */
#include "s10-does-not-exist.h"
int after_fatal(void);
#endif
