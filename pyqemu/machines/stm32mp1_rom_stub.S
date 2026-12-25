/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * STM32MP157A/D mask-ROM handoff stub (D74 2(a'), G2, U374).
 *
 * A rewritten, small A32 mask-ROM stub loaded at address 0 in the boot
 * ROM memory node.  Both Cortex-A7 cores reset there; the STM32 image
 * header is parsed by the Python machine handoff (pyqemu/machines/
 * stm32mp1_boot.py), which:
 *   - patches cpu0_entry_slot (offset 0x20) with the image entry point;
 *   - loads the STM32 v1 image at load_address - sizeof(header) so its
 *     payload starts at load_address;
 *   - writes BootAPIContext at 0x2FFC0000 and leaves it in r0 for CPU0
 *     (the stub sets r0 before branching through cpu0_entry_slot).
 *
 * Register and vector assumptions:
 *   - GICv2 MPCore base from RM0436/SVD: GICD at 0xA0021000, GICC at
 *     0xA0022000.  The core runs in Secure SVC at reset (QEMU's 32-bit
 *     EL3 model gives secure privileged modes Monitor privilege), so
 *     its GIC accesses use the Secure bank.
 *   - TAMP base from RM0436/SVD: 0x5C00A000; BOOT_API_CORE1 magic is
 *     TAMP_BKP4R (0x110) = 0xCA7FACE1 and the branch address is
 *     TAMP_BKP5R (0x114).
 *   - The 8-word A32 vector table sits at address 0 (the reset value of
 *     VBAR and MVBAR).  CPU1 sets SCR.IRQ so its IRQ is taken to the
 *     Monitor-mode vector at MVBAR + 0x18 and branches to BKP5 in
 *     Monitor mode, matching the warm entry expected by the next stage.
 *   - CPU1 enables the GIC distributor and CPU interface groups, PMR,
 *     and SGI 0 and SGI 8 (GICD_ISENABLER0 bits 0 and 8): the secure SGI
 *     0 of the PSCI CPU_ON protocol is interrupt ID 8, while an early
 *     secondary-release preamble may send ID 0; the handler EOIs
 *     non-ID-8 interrupts and returns to WFI.  CPU1 also masks only
 *     IRQ, so the SGI wakes WFI.
 *
 * Contract preserved from the mask ROM:
 *   - CPU0: r0 = 0x2FFC0000, then branch to the patched STM32 entry.
 *   - CPU1: wait in WFI; on IRQ read GICC_IAR (never IFSR), check SGI 8,
 *     write GICC_EOIR, check TAMP_BKP4R == 0xCA7FACE1 and branch to
 *     TAMP_BKP5R.
 *   - Interrupt status is cleared before the magic check so a failed
 *     check returns to WFI and a second SGI can be delivered.
 *
 * Instructions use only PC-relative branches to address-0 code and an
 * embedded literal slot, so the blob has no relocations.  The build
 * rule in pyqemu/machines/meson.build assembles it with llvm-mc and
 * llvm-objcopy; it is never checked into the source tree.
 */

        .syntax unified
        .arm
        .text

        /* STM32MP157 GICv2 and TAMP addresses (RM0436, SVD). */
        .equ GICD_OFFSET, 0x1000
        .equ GICD_CTLR, 0x000
        .equ GICD_ISENABLER0, 0x100
        .equ GICC_CTLR, 0x000
        .equ GICC_PMR, 0x004
        .equ GICC_IAR, 0x00C
        .equ GICC_EOIR, 0x010
        .equ TAMP_BKP4R, 0x110
        .equ TAMP_BKP5R, 0x114

        /* boot_api.h values used on the CPU1 wake path. */
        .equ BOOT_API_CORE1_MAGIC, 0xCA7FACE1
        .equ BOOT_API_CONTEXT_ADDR, 0x2FFC0000
        .equ SCR_IRQ, 2

vectors:
        b start                 /* 0x00 reset */
        b .                     /* 0x04 undefined instruction */
        b .                     /* 0x08 supervisor call */
        b .                     /* 0x0c prefetch abort */
        b .                     /* 0x10 data abort */
        b .                     /* 0x14 reserved */
        b irq_handler           /* 0x18 IRQ */
        b .                     /* 0x1c FIQ */

        /*
         * Offset 0x20: the machine handoff patches this word with the
         * STM32 image entry point before the stub is loaded at 0.
         */
cpu0_entry_slot:
        .word 0

start:
        mrc p15, 0, r0, c0, c0, 5       /* MPIDR */
        and r1, r0, #0xff
        cmp r1, #0
        beq primary

secondary:
        movw r4, #0x2000
        movt r4, #0xA002        /* r4 = GICC 0xA0022000 */
        sub r5, r4, #GICD_OFFSET        /* r5 = GICD 0xA0021000 */
        movw r6, #0xA000
        movt r6, #0x5C00        /* r6 = TAMP 0x5C00A000 */

        mov r0, #3
        str r0, [r5, #GICD_CTLR]        /* Group0 and Group1 */
        movw r0, #0x101
        str r0, [r5, #GICD_ISENABLER0]  /* SGI 0 and SGI 8 */
        movw r1, #0x3ff         /* IAR interrupt-ID mask */
        mov r0, #0xff
        str r0, [r4, #GICC_PMR]
        mov r0, #3
        str r0, [r4, #GICC_CTLR]        /* Group0 and Group1 */

        mrc p15, 0, r0, c1, c1, 0       /* SCR */
        orr r0, r0, #SCR_IRQ    /* route IRQ to Monitor mode */
        mcr p15, 0, r0, c1, c1, 0
        isb
        cpsie i

secondary_loop:
        wfi
        b secondary_loop

irq_handler:
        ldr r2, [r4, #GICC_IAR]
        and r3, r2, r1
        cmp r3, #8              /* secure SGI 0 is interrupt ID 8 */
        bne irq_other
        str r2, [r4, #GICC_EOIR]
        ldr r0, [r6, #TAMP_BKP4R]
        movw r3, #0xACE1
        movt r3, #0xCA7F        /* 0xCA7FACE1 */
        cmp r0, r3
        bne irq_return
        ldr r0, [r6, #TAMP_BKP5R]
        bx r0                   /* warm entry point */

irq_other:
        cmp r3, r1              /* spurious ID 1023: no EOI */
        beq irq_return
        str r2, [r4, #GICC_EOIR]
irq_return:
        subs pc, lr, #4

primary:
        movw r0, #0x0000
        movt r0, #0x2FFC        /* r0 = 0x2FFC0000, BootAPIContext */
        ldr pc, cpu0_entry_slot
