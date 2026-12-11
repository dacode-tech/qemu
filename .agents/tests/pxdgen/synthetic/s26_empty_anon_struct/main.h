/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S26_MAIN_H
#define S26_MAIN_H
/*
 * qemu:U146: an empty anonymous record as a named field, the
 * `struct {} end_reset_fields;` marker of target/arm/cpu.h's
 * CPUArchState.  Having no members, it was taken as a `struct X;`
 * forward and declared under clang's raw spelling,
 * `ctypedef struct struct (unnamed at <path>):`, beside its
 * pxdgen_anon_ declaration; Cython rejected it ("Syntax error in
 * struct or union definition").
 */
typedef struct S26State {
    int before;
    struct {} end_reset_fields;
    int after;
} S26State;
int s26_reset(S26State *s);
#endif
