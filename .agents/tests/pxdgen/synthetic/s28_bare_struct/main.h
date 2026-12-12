/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S28_MAIN_H
#define S28_MAIN_H
/*
 * qemu:U92: a struct tag with no same-name typedef.  C has `struct
 * S28Holder` but no `S28Holder`; the generator declared every struct
 * `ctypedef struct X:`, which Cython spells `X` in C, so C code naming
 * the struct failed (`'ClockPortInitElem' undeclared`, the
 * include/hw/core/qdev-clock.h shape below).  S28Fld is a bare forward,
 * the same error for a pointer.  S28Typed (the target/arm/cpu.h
 * ARMISARegisters forward typedef) and S28After (a typedef after the
 * definition) have a same-name typedef and keep `ctypedef struct`.
 */
struct S28Fld;

struct S28Holder {
    struct S28Fld *f;
    int n;
};

/* The ClockPortInitElem shape: only an array typedef names the tag. */
typedef struct S28Holder S28HolderArray[];

typedef struct S28Typed S28Typed;
struct S28Typed {
    struct S28Holder holder;
    struct S28Holder *next;
};

struct S28After {
    struct S28Holder h;
};
typedef struct S28After S28After;

struct S28Holder *s28_get(struct S28Holder *h, struct S28Fld *f,
                          S28Typed *t, S28After *a);
#endif
