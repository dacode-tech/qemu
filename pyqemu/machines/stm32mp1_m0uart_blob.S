/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * STM32MP157C-DK2 direct-boot T5 client of the M0 UART demo (qemu:D95
 * C5/C8, U507; .agents/knowledge/patterns/cortex-m0-uart-link.md
 * sections 4 and 8, test T5).
 *
 * A bare-metal A32 program, loaded by the DK2 direct boot (D69/D78) as
 * its "kernel" at DDR_BASE + 0x10000 and entered on CPU0 in non-secure
 * Hyp with the MMU off (r2 = the DTB, unused).  It runs the client side
 * of the section 4 line protocol on UART7 (0x40018000, the DK2's
 * serial2, ETZPC DECPROT 40) against the Cortex-M0 demo firmware
 * (pyqemu/machines/cortex_m0_uart_demo.S, the server), and reports on
 * the UART4 console (0x40010000):
 *
 *   HELLO             -> "M0 READY v1"   (retried until a reply: the
 *                                         link may not be up yet)
 *   PING t5-a         -> "PONG T5-A 1"
 *   PING xyz9         -> "PONG XYZ9 2"
 *   SUM 256 + bytes   -> "SUM 256 32640" (the bytes (37 * i + 11) & 0xff
 *                                         for i = 0..255, a permutation
 *                                         of 0..255, so the sum is
 *                                         32640)
 *   STAT              -> "STAT rx=..."   (printed as "T5 STAT ..." for
 *                                         the host to check the counts)
 *
 * then "T5-PASS" and a WFI loop; on a timeout or a wrong reply
 * "T5-FAIL <step> <line>" (step H, 1, 2, S, T) and the same loop.  A
 * "M0 READY v1" line where another reply is expected is skipped: the
 * M0's reset banner and the replies to HELLO retries may arrive late.
 *
 * Both UARTs are the C stm32mp1-usart with FIFOEN clear (the polled
 * path: TXE bit 7 before a TDR write, RXNE bit 5 before an RDR read;
 * D83), programmed as CR1 = UE | RE | TE and BRR 0x22B (115200 baud of
 * the model's fixed 64 MHz kernel clock, qemu:U457).  The model drops
 * bytes received while UE/RE are clear, so UART7 is enabled first.
 *
 * Position: everything is PC-relative (branches, the call macro) or
 * an offset from r10, the run-time address of _start; the strings sit
 * at fixed offsets (.org) so their offsets are plain constants, and
 * the blob has no relocations.  The stack and the line buffer are in
 * the DDR at fixed addresses above the image.  Built by pyqemu/machines/
 * meson.build with llvm-mc and llvm-objcopy (the pyqemu-m0uart-blob
 * alias); never checked in.
 */

        .syntax unified
        .arm
        .text

        .equ UART4, 0x40010000
        .equ UART7, 0x40018000
        .equ CR1, 0x00
        .equ BRR, 0x0C
        .equ ISR, 0x1C
        .equ RDR, 0x24
        .equ TDR, 0x28
        .equ CR1_ON, 0xD                /* UE | RE | TE, FIFOEN clear */
        .equ BRR_115200, 0x22B          /* 64 MHz / 115200 */
        .equ ISR_TXE, 0x80
        .equ ISR_RXNE, 0x20

        .equ STACK, 0xC0800000
        .equ LINE, 0xC0900000
        .equ LINE_MAX, 80

        /* per-character polls (ISR reads) before a timeout */
        .equ SHORT, 0x00040000          /* a HELLO reply */
        .equ LONG, 0x04000000           /* any later reply */
        .equ HELLO_TRIES, 0x4000

        /* the string offsets from _start (below) */
        .equ S_START, 0x020
        .equ S_HELLO, 0x040
        .equ S_READY, 0x060
        .equ S_PING1, 0x080
        .equ S_PONG1, 0x0A0
        .equ S_PING2, 0x0C0
        .equ S_PONG2, 0x0E0
        .equ S_SUM, 0x100
        .equ S_SUMOK, 0x120
        .equ S_STAT, 0x140
        .equ S_STATP, 0x160
        .equ S_T5, 0x180
        .equ S_NL, 0x1A0
        .equ S_PASS, 0x1C0
        .equ S_FAIL, 0x1E0

        /*
         * A call: "mov lr, pc" reads this instruction + 8, the one after
         * the branch.  llvm-mc leaves every "bl" to an R_ARM_CALL
         * relocation (for interworking), which a flat blob cannot have;
         * a local "b" it resolves.
         */
        .macro call target
        mov     lr, pc
        b       \target
        .endm

        .global _start
_start:
        sub     r10, pc, #8             /* r10 = _start */
        b       main

        .org S_START
        .asciz  "T5 START\n"
        .org S_HELLO
        .asciz  "HELLO\n"
        .org S_READY
        .asciz  "M0 READY v1"
        .org S_PING1
        .asciz  "PING t5-a\n"
        .org S_PONG1
        .asciz  "PONG T5-A 1"
        .org S_PING2
        .asciz  "PING xyz9\n"
        .org S_PONG2
        .asciz  "PONG XYZ9 2"
        .org S_SUM
        .asciz  "SUM 256\n"
        .org S_SUMOK
        .asciz  "SUM 256 32640"
        .org S_STAT
        .asciz  "STAT\n"
        .org S_STATP
        .asciz  "STAT rx="
        .org S_T5
        .asciz  "T5 "
        .org S_NL
        .asciz  "\n"
        .org S_PASS
        .asciz  "T5-PASS\n"
        .org S_FAIL
        .asciz  "T5-FAIL "

        .org 0x200
main:
        movw    sp, #:lower16:STACK
        movt    sp, #:upper16:STACK
        movw    r9, #:lower16:LINE
        movt    r9, #:upper16:LINE
        mov     r0, #0
        strb    r0, [r9]
        mov     r7, #'H'
        movw    r0, #:lower16:UART7
        movt    r0, #:upper16:UART7
        call      uart_init
        movw    r0, #:lower16:UART4
        movt    r0, #:upper16:UART4
        call      uart_init
        add     r1, r10, #S_START
        call      puts4

        /* HELLO until "M0 READY v1" */
        movw    r8, #HELLO_TRIES
hello_try:
        add     r1, r10, #S_HELLO
        call      puts7
hello_read:
        movw    r0, #:lower16:SHORT
        movt    r0, #:upper16:SHORT
        call      getline
        cmn     r0, #1
        beq     hello_retry
        add     r0, r10, #S_READY
        call      streq
        cmp     r0, #1
        beq     hello_ok
        b       hello_read              /* ERR for a partial HELLO */
hello_retry:
        subs    r8, r8, #1
        bne     hello_try
        b       fail
hello_ok:

        /* two PINGs, the M0's count 1 then 2 */
        mov     r7, #'1'
        add     r1, r10, #S_PING1
        add     r4, r10, #S_PONG1
        call      exchange
        mov     r7, #'2'
        add     r1, r10, #S_PING2
        add     r4, r10, #S_PONG2
        call      exchange

        /* SUM 256 and its bytes */
        mov     r7, #'S'
        add     r1, r10, #S_SUM
        call      puts7
        mov     r5, #256
        mov     r6, #11
sum_byte:
        movw    r0, #:lower16:UART7
        movt    r0, #:upper16:UART7
        and     r1, r6, #0xff
        call      putc
        add     r6, r6, #37
        subs    r5, r5, #1
        bne     sum_byte
        call      reply
        add     r0, r10, #S_SUMOK
        call      streq
        cmp     r0, #1
        bne     fail

        /* STAT, checked by the host from the console */
        mov     r7, #'T'
        add     r1, r10, #S_STAT
        call      puts7
        call      reply
        add     r0, r10, #S_STATP
        call      startswith
        cmp     r0, #1
        bne     fail
        add     r1, r10, #S_T5
        call      puts4
        mov     r1, r9
        call      puts4
        add     r1, r10, #S_NL
        call      puts4
        add     r1, r10, #S_PASS
        call      puts4
        b       spin

fail:
        add     r1, r10, #S_FAIL
        call      puts4
        movw    r0, #:lower16:UART4
        movt    r0, #:upper16:UART4
        mov     r1, r7
        call      putc
        movw    r0, #:lower16:UART4
        movt    r0, #:upper16:UART4
        mov     r1, #' '
        call      putc
        mov     r1, r9
        call      puts4
        add     r1, r10, #S_NL
        call      puts4
spin:
        wfi
        b       spin

/* exchange: send the string r1 on UART7, expect the reply r4 */
exchange:
        push    {r4, lr}
        call      puts7
        call      reply
        mov     r0, r4
        call      streq
        cmp     r0, #1
        bne     fail
        pop     {r4, pc}

/* reply: the next line on UART7 that is not "M0 READY v1" into LINE;
 * a timeout fails */
reply:
        push    {r4, lr}
1:
        movw    r0, #:lower16:LONG
        movt    r0, #:upper16:LONG
        call      getline
        cmn     r0, #1
        beq     fail
        add     r0, r10, #S_READY
        call      streq
        cmp     r0, #1
        beq     1b
        pop     {r4, pc}

/* uart_init: r0 = the UART base */
uart_init:
        mov     r1, #0
        str     r1, [r0, #CR1]
        movw    r1, #BRR_115200
        str     r1, [r0, #BRR]
        mov     r1, #CR1_ON
        str     r1, [r0, #CR1]
        bx      lr

/* putc: r0 = the UART base, r1 = the byte; clobbers r2 */
putc:
        ldr     r2, [r0, #ISR]
        tst     r2, #ISR_TXE
        beq     putc
        str     r1, [r0, #TDR]
        bx      lr

/* puts4/puts7: the NUL-terminated string r1 on UART4/UART7 */
puts4:
        movw    r0, #:lower16:UART4
        movt    r0, #:upper16:UART4
        b       puts
puts7:
        movw    r0, #:lower16:UART7
        movt    r0, #:upper16:UART7
puts:
        push    {r4, r5, lr}
        mov     r4, r0
        mov     r5, r1
1:
        ldrb    r1, [r5], #1
        cmp     r1, #0
        popeq   {r4, r5, pc}
        mov     r0, r4
        call      putc
        b       1b

/* getline: a line from UART7 into LINE (NUL-terminated, CR dropped,
 * bytes past LINE_MAX dropped), r0 = the polls per byte; returns its
 * length, or -1 on a timeout */
getline:
        push    {r4, r5, r6, lr}
        mov     r6, r0
        mov     r5, #0
1:
        movw    r0, #:lower16:UART7
        movt    r0, #:upper16:UART7
        mov     r1, r6
2:
        ldr     r2, [r0, #ISR]
        tst     r2, #ISR_RXNE
        bne     3f
        subs    r1, r1, #1
        bne     2b
        mov     r0, #0
        strb    r0, [r9, r5]
        mvn     r0, #0
        pop     {r4, r5, r6, pc}
3:
        ldr     r4, [r0, #RDR]
        and     r4, r4, #0xff
        cmp     r4, #'\r'
        beq     1b
        cmp     r4, #'\n'
        beq     4f
        cmp     r5, #LINE_MAX
        bhs     1b
        strb    r4, [r9, r5]
        add     r5, r5, #1
        b       1b
4:
        mov     r0, #0
        strb    r0, [r9, r5]
        mov     r0, r5
        pop     {r4, r5, r6, pc}

/* streq: r0 = 1 if LINE equals the string r0, else 0 */
streq:
        mov     r1, r9
1:
        ldrb    r2, [r0], #1
        ldrb    r3, [r1], #1
        cmp     r2, r3
        movne   r0, #0
        bxne    lr
        cmp     r2, #0
        bne     1b
        mov     r0, #1
        bx      lr

/* startswith: r0 = 1 if LINE starts with the string r0, else 0 */
startswith:
        mov     r1, r9
1:
        ldrb    r2, [r0], #1
        cmp     r2, #0
        moveq   r0, #1
        bxeq    lr
        ldrb    r3, [r1], #1
        cmp     r2, r3
        beq     1b
        mov     r0, #0
        bx      lr
