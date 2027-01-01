/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Cortex-M0 UART demo firmware (qemu:D95 C3, U506).
 *
 * A small Thumb-1 (ARMv6-M) program for the pyqemu Cortex-M0 demo board
 * (pyqemu/machines/cortex_m0_demo.py) and, unchanged, the stock
 * "microbit" board: both have the flash at 0, 16 KiB of SRAM at
 * 0x20000000 and the nRF51 UART at 0x40002000 on NVIC IRQ 2.  It speaks
 * the line protocol of .agents/knowledge/patterns/cortex-m0-uart-link.md
 * section 4 on that UART:
 *
 *   HELLO            -> "M0 READY v1\n" (also printed once at reset)
 *   PING <token>     -> "PONG <TOKEN> <n>\n", the token upper-cased and
 *                       n the decimal count of PINGs since reset
 *   SUM <len>        -> then <len> raw bytes -> "SUM <len> <sum16>\n",
 *                       the 16-bit sum of those bytes
 *   STAT             -> "STAT rx=<bytes> lines=<n> err=<n>\n"
 *   anything else    -> "ERR\n"
 *
 * Lines end with "\n", carry at most 64 bytes, "\r" is ignored; a longer
 * line is an ERR.  rx counts every byte the main loop took from the RX
 * ring (SUM payload and the STAT line itself included), lines every
 * "\n" outside a SUM payload (the current one included), err every ERR
 * reply before this line.
 *
 * RX: the UART RXDRDY interrupt (NVIC IRQ 2) moves bytes into a
 * 256-byte ring in SRAM.  For each byte it clears RXDRDY first, then
 * reads RXD: the QEMU model sets RXDRDY again on an RXD read that leaves
 * bytes queued, so "read, then clear" could strand the rest of the FIFO.
 * On a full ring it masks the UART interrupt (INTENCLR) and leaves the
 * FIFO, and with it the chardev, back-pressured; the main loop drains
 * the UART again and re-enables the interrupt on every iteration.
 * The main loop sleeps while the ring is empty without a lost wakeup:
 * "cpsid i; check; wfi; cpsie i" (a pending interrupt wakes WFI even
 * with PRIMASK set, and is taken at the cpsie).  TX is polled: clear
 * TXDRDY, write TXD, wait for TXDRDY (a TXD write while a byte is
 * pending is dropped by the model).
 *
 * The vector table at 0 holds the initial SP (the top of SRAM), the
 * reset handler and the UART handler at vector 16 + 2; every other
 * vector is the fault handler, which prints "M0 FAULT" once and sleeps.
 *
 * No relocation: every address is a constant or a difference of two
 * labels of this one section (assembled at 0), and every branch is
 * PC-relative, so llvm-objcopy -O binary gives the final image.  The
 * build rule in pyqemu/machines/meson.build assembles it with llvm-mc
 * (thumbv6m-none-eabi, cortex-m0); it is never checked into the tree.
 */

        .syntax unified
        .cpu cortex-m0
        .thumb
        .text

        .equ SRAM_BASE, 0x20000000
        .equ SRAM_TOP, 0x20004000

        /* nRF51 UART (RM v3.0 section 29; include/hw/char/nrf51_uart.h) */
        .equ UART, 0x40002000
        .equ UART_STARTRX, 0x000
        .equ UART_STARTTX, 0x008
        .equ UART_EV, 0x40002100        /* events */
        .equ EV_RXDRDY, 0x08            /* 0x108 */
        .equ EV_TXDRDY, 0x1c            /* 0x11c */
        .equ UART_INTENSET, 0x40002304
        .equ UART_INTENCLR, 0x40002308
        .equ INTEN_RXDRDY, 4            /* bit 2 */
        .equ UART_CFG, 0x40002500
        .equ CFG_ENABLE, 0x00           /* 0x500, 4 = enabled */
        .equ CFG_RXD, 0x18              /* 0x518 */
        .equ CFG_TXD, 0x1c              /* 0x51c */
        .equ UART_IRQ, 2
        .equ NVIC_ISER, 0xe000e100

        /* SRAM layout: the RX ring, the variables, the line buffer */
        .equ RING, SRAM_BASE            /* 256 bytes */
        .equ VARS, SRAM_BASE + 0x100
        .equ V_HEAD, 0                  /* ring write index (IRQ) */
        .equ V_TAIL, 4                  /* ring read index (main) */
        .equ V_PINGS, 8
        .equ V_RX, 12
        .equ V_LINES, 16
        .equ V_ERRS, 20
        .equ V_LEN, 24                  /* bytes in the line buffer */
        .equ V_SUM_LEFT, 28             /* SUM payload bytes to come */
        .equ V_SUM_ACC, 32
        .equ V_SUM_LEN, 36
        .equ V_LONG, 40                 /* the line overflowed */
        .equ V_FAULT, 44                /* the fault message was printed */
        .equ V_SIZE, 48
        .equ LINE, SRAM_BASE + 0x200
        .equ LINE_MAX, 64

        .equ NUM_VECTORS, 16 + 32

/* 0: the vector table (the image is linked at 0, so label - vectors is
 * the address; bit 0 set for Thumb) */
vectors:
        .word SRAM_TOP
        .word reset - vectors + 1
        .rept UART_IRQ + 14
        .word fault - vectors + 1
        .endr
        .word uart_irq - vectors + 1
        .rept NUM_VECTORS - 16 - UART_IRQ - 1
        .word fault - vectors + 1
        .endr

reset:
        /* the variables: SRAM is not cleared by a system reset */
        ldr     r0, =VARS
        movs    r1, #0
        movs    r2, #0
1:      str     r1, [r0, r2]
        adds    r2, #4
        cmp     r2, #V_SIZE
        blo     1b
        /* the UART: ENABLE = 4, STARTTX, STARTRX, RXDRDY interrupt */
        ldr     r0, =UART_CFG
        movs    r1, #4
        str     r1, [r0, #CFG_ENABLE]
        ldr     r0, =UART
        movs    r1, #1
        str     r1, [r0, #UART_STARTTX]
        str     r1, [r0, #UART_STARTRX]
        ldr     r0, =UART_INTENSET
        movs    r1, #INTEN_RXDRDY
        str     r1, [r0]
        ldr     r0, =NVIC_ISER
        movs    r1, #(1 << UART_IRQ)
        str     r1, [r0]
        bl      say_ready
        cpsie   i

main_loop:
        cpsid   i
        /* what the interrupt left in the FIFO on a full ring, then the
         * interrupt enabled again */
        bl      drain_rx
        ldr     r0, =UART_INTENSET
        movs    r1, #INTEN_RXDRDY
        str     r1, [r0]
        ldr     r3, =VARS
        ldr     r1, [r3, #V_HEAD]
        ldr     r2, [r3, #V_TAIL]
        cmp     r1, r2
        bne     have_byte
        wfi
        cpsie   i
        b       main_loop
have_byte:
        cpsie   i
        ldr     r0, =RING
        ldrb    r0, [r0, r2]
        adds    r2, #1
        uxtb    r2, r2
        str     r2, [r3, #V_TAIL]
        bl      handle_byte
        b       main_loop

/* The UART interrupt: the FIFO into the ring. */
uart_irq:
        push    {lr}
        bl      drain_rx
        pop     {pc}

/* Move received bytes into the ring while RXDRDY is set and the ring
 * has room; on a full ring mask the UART interrupt.  Clobbers r0-r3. */
drain_rx:
        push    {r4, r5, r6}
        ldr     r0, =UART_EV
        ldr     r3, =VARS
        ldr     r5, =UART_CFG
        ldr     r6, =RING
drain_loop:
        ldr     r1, [r0, #EV_RXDRDY]
        cmp     r1, #0
        beq     drain_done
        ldr     r4, [r3, #V_HEAD]
        adds    r1, r4, #1
        uxtb    r1, r1
        ldr     r2, [r3, #V_TAIL]
        cmp     r1, r2
        beq     drain_full
        movs    r2, #0
        str     r2, [r0, #EV_RXDRDY]    /* clear first ... */
        ldr     r2, [r5, #CFG_RXD]      /* ... then read */
        strb    r2, [r6, r4]
        str     r1, [r3, #V_HEAD]
        b       drain_loop
drain_full:
        ldr     r1, =UART_INTENCLR
        movs    r2, #INTEN_RXDRDY
        str     r2, [r1]
drain_done:
        pop     {r4, r5, r6}
        bx      lr

        .ltorg

/* One received byte (r0). */
handle_byte:
        push    {r4, lr}
        ldr     r4, =VARS
        ldr     r1, [r4, #V_RX]
        adds    r1, #1
        str     r1, [r4, #V_RX]
        ldr     r1, [r4, #V_SUM_LEFT]
        cmp     r1, #0
        beq     hb_line
        /* a SUM payload byte */
        subs    r1, #1
        str     r1, [r4, #V_SUM_LEFT]
        ldr     r2, [r4, #V_SUM_ACC]
        adds    r2, r2, r0
        uxth    r2, r2
        str     r2, [r4, #V_SUM_ACC]
        cmp     r1, #0
        bne     hb_done
        bl      say_sum
        b       hb_done
hb_line:
        cmp     r0, #'\r'
        beq     hb_done
        cmp     r0, #'\n'
        beq     hb_eol
        ldr     r1, [r4, #V_LEN]
        cmp     r1, #LINE_MAX
        bhs     hb_long
        ldr     r2, =LINE
        strb    r0, [r2, r1]
        adds    r1, #1
        str     r1, [r4, #V_LEN]
        b       hb_done
hb_long:
        movs    r1, #1
        str     r1, [r4, #V_LONG]
        b       hb_done
hb_eol:
        ldr     r1, [r4, #V_LINES]
        adds    r1, #1
        str     r1, [r4, #V_LINES]
        bl      do_line
        movs    r1, #0
        str     r1, [r4, #V_LEN]
        str     r1, [r4, #V_LONG]
hb_done:
        pop     {r4, pc}

/* A complete line in LINE (V_LEN bytes). */
do_line:
        push    {r4, r5, r6, lr}
        ldr     r4, =VARS
        ldr     r5, [r4, #V_LEN]
        ldr     r1, [r4, #V_LONG]
        cmp     r1, #0
        bne     dl_err
        /* HELLO */
        cmp     r5, #5
        bne     1f
        ldr     r0, =(s_hello - vectors)
        movs    r1, #5
        bl      line_prefix
        cmp     r0, #0
        beq     1f
        bl      say_ready
        b       dl_done
1:      /* STAT */
        cmp     r5, #4
        bne     2f
        ldr     r0, =(s_stat - vectors)
        movs    r1, #4
        bl      line_prefix
        cmp     r0, #0
        beq     2f
        bl      say_stat
        b       dl_done
2:      /* PING <token>, a token of one byte or more */
        cmp     r5, #6
        blo     3f
        ldr     r0, =(s_ping - vectors)
        movs    r1, #5
        bl      line_prefix
        cmp     r0, #0
        beq     3f
        bl      say_pong
        b       dl_done
3:      /* SUM <len> */
        cmp     r5, #5
        blo     dl_err
        ldr     r0, =(s_sum - vectors)
        movs    r1, #4
        bl      line_prefix
        cmp     r0, #0
        beq     dl_err
        /* decimal digits from LINE + 4 to the end, at most 9 */
        subs    r6, r5, #4
        cmp     r6, #9
        bhi     dl_err
        ldr     r2, =LINE + 4
        movs    r0, #0
        movs    r3, #10
4:      ldrb    r1, [r2]
        subs    r1, #'0'
        cmp     r1, #9
        bhi     dl_err
        muls    r0, r3, r0
        adds    r0, r0, r1
        adds    r2, #1
        subs    r6, #1
        bne     4b
        str     r0, [r4, #V_SUM_LEN]
        str     r0, [r4, #V_SUM_LEFT]
        movs    r1, #0
        str     r1, [r4, #V_SUM_ACC]
        cmp     r0, #0
        bne     dl_done
        bl      say_sum                 /* SUM 0: nothing to wait for */
        b       dl_done
dl_err:
        ldr     r1, [r4, #V_ERRS]
        adds    r1, #1
        str     r1, [r4, #V_ERRS]
        ldr     r0, =(s_err - vectors)
        bl      puts
dl_done:
        pop     {r4, r5, r6, pc}

/* r0 = 1 if LINE starts with the r1 bytes at r0, else 0. */
line_prefix:
        push    {r4}
        ldr     r2, =LINE
1:      ldrb    r3, [r0]
        ldrb    r4, [r2]
        cmp     r3, r4
        bne     2f
        adds    r0, #1
        adds    r2, #1
        subs    r1, #1
        bne     1b
        movs    r0, #1
        pop     {r4}
        bx      lr
2:      movs    r0, #0
        pop     {r4}
        bx      lr

        .ltorg

say_ready:
        push    {lr}
        ldr     r0, =(s_ready - vectors)
        bl      puts
        pop     {pc}

/* "PONG <TOKEN> <n>\n" for the PING line in LINE. */
say_pong:
        push    {r4, r5, r6, lr}
        ldr     r4, =VARS
        ldr     r0, [r4, #V_PINGS]
        adds    r0, #1
        str     r0, [r4, #V_PINGS]
        ldr     r0, =(s_pong - vectors)
        bl      puts
        ldr     r5, =LINE + 5
        ldr     r6, [r4, #V_LEN]
        subs    r6, #5
1:      ldrb    r0, [r5]
        movs    r1, r0
        subs    r1, #'a'
        cmp     r1, #('z' - 'a')
        bhi     2f
        subs    r0, #('a' - 'A')
2:      bl      putc
        adds    r5, #1
        subs    r6, #1
        bne     1b
        movs    r0, #' '
        bl      putc
        ldr     r0, [r4, #V_PINGS]
        bl      put_dec
        movs    r0, #'\n'
        bl      putc
        pop     {r4, r5, r6, pc}

/* "SUM <len> <sum16>\n" */
say_sum:
        push    {r4, lr}
        ldr     r4, =VARS
        ldr     r0, =(s_sum - vectors)
        bl      puts
        ldr     r0, [r4, #V_SUM_LEN]
        bl      put_dec
        movs    r0, #' '
        bl      putc
        ldr     r0, [r4, #V_SUM_ACC]
        bl      put_dec
        movs    r0, #'\n'
        bl      putc
        pop     {r4, pc}

/* "STAT rx=<bytes> lines=<n> err=<n>\n" */
say_stat:
        push    {r4, lr}
        ldr     r4, =VARS
        ldr     r0, =(s_stat_rx - vectors)
        bl      puts
        ldr     r0, [r4, #V_RX]
        bl      put_dec
        ldr     r0, =(s_stat_lines - vectors)
        bl      puts
        ldr     r0, [r4, #V_LINES]
        bl      put_dec
        ldr     r0, =(s_stat_err - vectors)
        bl      puts
        ldr     r0, [r4, #V_ERRS]
        bl      put_dec
        movs    r0, #'\n'
        bl      putc
        pop     {r4, pc}

        .ltorg

/* The NUL-terminated string at r0. */
puts:
        push    {r4, lr}
        movs    r4, r0
1:      ldrb    r0, [r4]
        cmp     r0, #0
        beq     2f
        bl      putc
        adds    r4, #1
        b       1b
2:      pop     {r4, pc}

/* r0 in decimal, no leading zeros; ARMv6-M has no divide, so each digit
 * is a subtract loop over the powers of ten. */
put_dec:
        push    {r4, r5, r6, r7, lr}
        movs    r4, r0
        ldr     r5, =(pow10 - vectors)
        movs    r7, #0                  /* a digit was printed */
1:      ldr     r6, [r5]
        cmp     r6, #1
        beq     3f
        movs    r0, #'0'
2:      cmp     r4, r6
        blo     4f
        subs    r4, r4, r6
        adds    r0, #1
        b       2b
4:      cmp     r0, #'0'
        bne     5f
        cmp     r7, #0
        beq     6f
5:      movs    r7, #1
        bl      putc
6:      adds    r5, #4
        b       1b
3:      movs    r0, r4
        adds    r0, #'0'
        bl      putc
        pop     {r4, r5, r6, r7, pc}

/* Send r0: clear TXDRDY, write TXD, wait for TXDRDY.  Clobbers r1, r2. */
putc:
        ldr     r1, =UART_EV
        movs    r2, #0
        str     r2, [r1, #EV_TXDRDY]
        ldr     r2, =UART_CFG
        str     r0, [r2, #CFG_TXD]
1:      ldr     r2, [r1, #EV_TXDRDY]
        cmp     r2, #0
        beq     1b
        bx      lr

/* Every other exception: "M0 FAULT\n" once, then sleep. */
fault:
        cpsid   i
        ldr     r4, =VARS
        ldr     r0, [r4, #V_FAULT]
        cmp     r0, #0
        bne     1f
        movs    r0, #1
        str     r0, [r4, #V_FAULT]
        ldr     r0, =(s_fault - vectors)
        bl      puts
1:      wfi
        b       1b

        .ltorg

        .balign 4
pow10:
        .word 1000000000, 100000000, 10000000, 1000000, 100000
        .word 10000, 1000, 100, 10, 1

s_ready:        .asciz "M0 READY v1\n"
s_hello:        .asciz "HELLO"
s_stat:         .asciz "STAT"
s_ping:         .asciz "PING "
s_pong:         .asciz "PONG "
s_sum:          .asciz "SUM "
s_err:          .asciz "ERR\n"
s_stat_rx:      .asciz "STAT rx="
s_stat_lines:   .asciz " lines="
s_stat_err:     .asciz " err="
s_fault:        .asciz "M0 FAULT\n"
        .balign 4
