/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S27_MAIN_H
#define S27_MAIN_H
/*
 * qemu:U148, qemu:U138: a named record defined inside a record body.
 * C puts the tag in the enclosing (file) scope.  The generator emitted
 * the definition as a `ctypedef` nested in the outer struct body and
 * named the field through it (`S27CPU.S27ISARegs isar`); Cython
 * rejected both ("Syntax error in C variable declaration").
 *
 * S27ISARegs is the target/arm/cpu.h ARMISARegisters shape: a
 * file-scope forward typedef, then the definition nested in the CPU
 * struct and used as a field.  The forward typedef also made the
 * collector forward the tag (`ctypedef struct S27ISARegs: pass`)
 * beside the nested definition.
 */
typedef struct S27ISARegs S27ISARegs;

typedef struct S27CPU {
    int core_count;
    struct S27ISARegs {
        unsigned int mvfr0;
        unsigned long long idregs[4];
    } isar;
    struct S27Inner {
        int x;
    } inner;
    unsigned int reset_fpsid;
} S27CPU;

typedef struct S27Inner S27Inner;

int s27_get(S27CPU *cpu, const S27ISARegs *id, S27Inner *in);
#endif
