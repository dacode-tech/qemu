/*
 * STM32L4X5 USART (Universal Synchronous Asynchronous Receiver Transmitter)
 *
 * Copyright (c) 2023 Arnaud Minier <arnaud.minier@telecom-paris.fr>
 * Copyright (c) 2023 Inès Varhol <ines.varhol@telecom-paris.fr>
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * This work is licensed under the terms of the GNU GPL, version 2 or later.
 * See the COPYING file in the top-level directory.
 *
 * The STM32L4X5 USART is heavily inspired by the stm32f2xx_usart
 * by Alistair Francis.
 * The reference used is the STMicroElectronics RM0351 Reference manual
 * for STM32L4x5 and STM32L4x6 advanced Arm ® -based 32-bit MCUs.
 *
 * The STM32MP15 USART (TYPE_STM32MP1_USART) follows RM0436 and the ST
 * STM32MP157x SVD (USART1..USART6, UART4/5/7/8): the same CR1..TDR
 * layout plus the TX/RX FIFOs, PRESC and the identification registers.
 */

#include "qemu/osdep.h"
#include "qemu/host-utils.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qapi/error.h"
#include "chardev/char-fe.h"
#include "chardev/char-serial.h"
#include "migration/vmstate.h"
#include "hw/char/stm32l4x5_usart.h"
#include "hw/core/clock.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-properties-system.h"
#include "hw/core/registerfields.h"
#include "trace.h"


REG32(CR1, 0x00)
    FIELD(CR1, M1, 28, 1)    /* Word length (part 2, see M0) */
    FIELD(CR1, EOBIE, 27, 1) /* End of Block interrupt enable */
    FIELD(CR1, RTOIE, 26, 1) /* Receiver timeout interrupt enable */
    FIELD(CR1, DEAT, 21, 5)  /* Driver Enable assertion time */
    FIELD(CR1, DEDT, 16, 5)  /* Driver Enable de-assertion time */
    FIELD(CR1, OVER8, 15, 1) /* Oversampling mode */
    FIELD(CR1, CMIE, 14, 1)  /* Character match interrupt enable */
    FIELD(CR1, MME, 13, 1)   /* Mute mode enable */
    FIELD(CR1, M0, 12, 1)    /* Word length (part 1, see M1) */
    FIELD(CR1, WAKE, 11, 1)  /* Receiver wakeup method */
    FIELD(CR1, PCE, 10, 1)   /* Parity control enable */
    FIELD(CR1, PS, 9, 1)     /* Parity selection */
    FIELD(CR1, PEIE, 8, 1)   /* PE interrupt enable */
    FIELD(CR1, TXEIE, 7, 1)  /* TXE interrupt enable */
    FIELD(CR1, TCIE, 6, 1)   /* Transmission complete interrupt enable */
    FIELD(CR1, RXNEIE, 5, 1) /* RXNE interrupt enable */
    FIELD(CR1, IDLEIE, 4, 1) /* IDLE interrupt enable */
    FIELD(CR1, TE, 3, 1)     /* Transmitter enable */
    FIELD(CR1, RE, 2, 1)     /* Receiver enable */
    FIELD(CR1, UESM, 1, 1)   /* USART enable in Stop mode */
    FIELD(CR1, UE, 0, 1)     /* USART enable */
REG32(CR2, 0x04)
    FIELD(CR2, ADD_1, 28, 4)    /* ADD[7:4] */
    FIELD(CR2, ADD_0, 24, 4)    /* ADD[3:0] */
    FIELD(CR2, RTOEN, 23, 1)    /* Receiver timeout enable */
    FIELD(CR2, ABRMOD, 21, 2)   /* Auto baud rate mode */
    FIELD(CR2, ABREN, 20, 1)    /* Auto baud rate enable */
    FIELD(CR2, MSBFIRST, 19, 1) /* Most significant bit first */
    FIELD(CR2, DATAINV, 18, 1)  /* Binary data inversion */
    FIELD(CR2, TXINV, 17, 1)    /* TX pin active level inversion */
    FIELD(CR2, RXINV, 16, 1)    /* RX pin active level inversion */
    FIELD(CR2, SWAP, 15, 1)     /* Swap RX/TX pins */
    FIELD(CR2, LINEN, 14, 1)    /* LIN mode enable */
    FIELD(CR2, STOP, 12, 2)     /* STOP bits */
    FIELD(CR2, CLKEN, 11, 1)    /* Clock enable */
    FIELD(CR2, CPOL, 10, 1)     /* Clock polarity */
    FIELD(CR2, CPHA, 9, 1)      /* Clock phase */
    FIELD(CR2, LBCL, 8, 1)      /* Last bit clock pulse */
    FIELD(CR2, LBDIE, 6, 1)     /* LIN break detection interrupt enable */
    FIELD(CR2, LBDL, 5, 1)      /* LIN break detection length */
    FIELD(CR2, ADDM7, 4, 1)     /* 7-bit / 4-bit Address Detection */

REG32(CR3, 0x08)
    /* TCBGTIE only on STM32L496xx/4A6xx devices */
    FIELD(CR3, UCESM, 23, 1)   /* USART Clock Enable in Stop Mode */
    FIELD(CR3, WUFIE, 22, 1)   /* Wakeup from Stop mode interrupt enable */
    FIELD(CR3, WUS, 20, 2)     /* Wakeup from Stop mode interrupt flag selection */
    FIELD(CR3, SCARCNT, 17, 3) /* Smartcard auto-retry count */
    FIELD(CR3, DEP, 15, 1)     /* Driver enable polarity selection */
    FIELD(CR3, DEM, 14, 1)     /* Driver enable mode */
    FIELD(CR3, DDRE, 13, 1)    /* DMA Disable on Reception Error */
    FIELD(CR3, OVRDIS, 12, 1)  /* Overrun Disable */
    FIELD(CR3, ONEBIT, 11, 1)  /* One sample bit method enable */
    FIELD(CR3, CTSIE, 10, 1)   /* CTS interrupt enable */
    FIELD(CR3, CTSE, 9, 1)     /* CTS enable */
    FIELD(CR3, RTSE, 8, 1)     /* RTS enable */
    FIELD(CR3, DMAT, 7, 1)     /* DMA enable transmitter */
    FIELD(CR3, DMAR, 6, 1)     /* DMA enable receiver */
    FIELD(CR3, SCEN, 5, 1)     /* Smartcard mode enable */
    FIELD(CR3, NACK, 4, 1)     /* Smartcard NACK enable */
    FIELD(CR3, HDSEL, 3, 1)    /* Half-duplex selection */
    FIELD(CR3, IRLP, 2, 1)     /* IrDA low-power */
    FIELD(CR3, IREN, 1, 1)     /* IrDA mode enable */
    FIELD(CR3, EIE, 0, 1)      /* Error interrupt enable */
REG32(BRR, 0x0C)
    FIELD(BRR, BRR, 0, 16)
REG32(GTPR, 0x10)
    FIELD(GTPR, GT, 8, 8)  /* Guard time value */
    FIELD(GTPR, PSC, 0, 8) /* Prescaler value */
REG32(RTOR, 0x14)
    FIELD(RTOR, BLEN, 24, 8) /* Block Length */
    FIELD(RTOR, RTO, 0, 24)  /* Receiver timeout value */
REG32(RQR, 0x18)
    FIELD(RQR, TXFRQ, 4, 1)  /* Transmit data flush request */
    FIELD(RQR, RXFRQ, 3, 1)  /* Receive data flush request */
    FIELD(RQR, MMRQ, 2, 1)   /* Mute mode request */
    FIELD(RQR, SBKRQ, 1, 1)  /* Send break request */
    FIELD(RQR, ABBRRQ, 0, 1) /* Auto baud rate request */
REG32(ISR, 0x1C)
    /* TCBGT only for STM32L475xx/476xx/486xx devices */
    FIELD(ISR, REACK, 22, 1) /* Receive enable acknowledge flag */
    FIELD(ISR, TEACK, 21, 1) /* Transmit enable acknowledge flag */
    FIELD(ISR, WUF, 20, 1)   /* Wakeup from Stop mode flag */
    FIELD(ISR, RWU, 19, 1)   /* Receiver wakeup from Mute mode */
    FIELD(ISR, SBKF, 18, 1)  /* Send break flag */
    FIELD(ISR, CMF, 17, 1)   /* Character match flag */
    FIELD(ISR, BUSY, 16, 1)  /* Busy flag */
    FIELD(ISR, ABRF, 15, 1)  /* Auto Baud rate flag */
    FIELD(ISR, ABRE, 14, 1)  /* Auto Baud rate error */
    FIELD(ISR, EOBF, 12, 1)  /* End of block flag */
    FIELD(ISR, RTOF, 11, 1)  /* Receiver timeout */
    FIELD(ISR, CTS, 10, 1)   /* CTS flag */
    FIELD(ISR, CTSIF, 9, 1)  /* CTS interrupt flag */
    FIELD(ISR, LBDF, 8, 1)   /* LIN break detection flag */
    FIELD(ISR, TXE, 7, 1)    /* Transmit data register empty */
    FIELD(ISR, TC, 6, 1)     /* Transmission complete */
    FIELD(ISR, RXNE, 5, 1)   /* Read data register not empty */
    FIELD(ISR, IDLE, 4, 1)   /* Idle line detected */
    FIELD(ISR, ORE, 3, 1)    /* Overrun error */
    FIELD(ISR, NF, 2, 1)     /* START bit Noise detection flag */
    FIELD(ISR, FE, 1, 1)     /* Framing Error */
    FIELD(ISR, PE, 0, 1)     /* Parity Error */
REG32(ICR, 0x20)
    FIELD(ICR, WUCF, 20, 1)   /* Wakeup from Stop mode clear flag */
    FIELD(ICR, CMCF, 17, 1)   /* Character match clear flag */
    FIELD(ICR, EOBCF, 12, 1)  /* End of block clear flag */
    FIELD(ICR, RTOCF, 11, 1)  /* Receiver timeout clear flag */
    FIELD(ICR, CTSCF, 9, 1)   /* CTS clear flag */
    FIELD(ICR, LBDCF, 8, 1)   /* LIN break detection clear flag */
    /* TCBGTCF only on STM32L496xx/4A6xx devices */
    FIELD(ICR, TCCF, 6, 1)    /* Transmission complete clear flag */
    FIELD(ICR, IDLECF, 4, 1)  /* Idle line detected clear flag */
    FIELD(ICR, ORECF, 3, 1)   /* Overrun error clear flag */
    FIELD(ICR, NCF, 2, 1)     /* Noise detected clear flag */
    FIELD(ICR, FECF, 1, 1)    /* Framing error clear flag */
    FIELD(ICR, PECF, 0, 1)    /* Parity error clear flag */
REG32(RDR, 0x24)
    FIELD(RDR, RDR, 0, 9)
REG32(TDR, 0x28)
    FIELD(TDR, TDR, 0, 9)

/*
 * STM32MP15 USART (RM0436; register and bit positions and reset values
 * from the ST STM32MP157x SVD, peripheral USART1 and those derived from
 * it).  Only the differences from the STM32L4x5 USART are listed.
 */
    FIELD(CR1, RXFFIE, 31, 1)  /* RXFIFO full interrupt enable */
    FIELD(CR1, TXFEIE, 30, 1)  /* TXFIFO empty interrupt enable */
    FIELD(CR1, FIFOEN, 29, 1)  /* FIFO mode enable */
    FIELD(CR3, TXFTCFG, 29, 3) /* TXFIFO threshold configuration */
    FIELD(CR3, RXFTIE, 28, 1)  /* RXFIFO threshold interrupt enable */
    FIELD(CR3, RXFTCFG, 25, 3) /* RXFIFO threshold configuration */
    FIELD(CR3, TCBGTIE, 24, 1) /* TC before guard time interrupt enable */
    FIELD(CR3, TXFTIE, 23, 1)  /* TXFIFO threshold interrupt enable */
    /* In FIFO mode, ISR.RXNE is RXFNE and ISR.TXE is TXFNF */
    FIELD(ISR, TXFT, 27, 1)    /* TXFIFO threshold flag */
    FIELD(ISR, RXFT, 26, 1)    /* RXFIFO threshold flag */
    FIELD(ISR, TCBGT, 25, 1)   /* TC before guard time flag */
    FIELD(ISR, RXFF, 24, 1)    /* RXFIFO full */
    FIELD(ISR, TXFE, 23, 1)    /* TXFIFO empty */
    FIELD(ISR, UDR, 13, 1)     /* SPI slave underrun error flag */
    FIELD(ICR, UDRCF, 13, 1)   /* SPI slave underrun clear flag */
    FIELD(ICR, TCBGTCF, 7, 1)  /* TC before guard time clear flag */
    FIELD(ICR, TXFECF, 5, 1)   /* TXFIFO empty clear flag */
REG32(PRESC, 0x2C)
    FIELD(PRESC, PRESCALER, 0, 4)
REG32(HWCFGR2, 0x3EC)
    FIELD(HWCFGR2, CFG2, 4, 4)   /* SPI_SLAVE */
    FIELD(HWCFGR2, CFG1, 0, 4)   /* LOG_FIFO_DEPTH_RX */
REG32(HWCFGR1, 0x3F0)
    FIELD(HWCFGR1, CFG8, 28, 4)  /* LOG_FIFO_DEPTH_TX */
    FIELD(HWCFGR1, CFG4, 12, 4)  /* SMARTCARD_SEL: USARTx only */
    FIELD(HWCFGR1, CFG1, 0, 4)   /* SCLK_EXTRACT: USARTx only */
REG32(VERR, 0x3F4)
REG32(IPIDR, 0x3F8)
REG32(SIDR, 0x3FC)

static void stm32l4x5_update_isr(Stm32l4x5UsartBaseState *s)
{
    if (s->cr1 & R_CR1_TE_MASK) {
        s->isr |= R_ISR_TEACK_MASK;
    } else {
        s->isr &= ~R_ISR_TEACK_MASK;
    }

    if (s->cr1 & R_CR1_RE_MASK) {
        s->isr |= R_ISR_REACK_MASK;
    } else {
        s->isr &= ~R_ISR_REACK_MASK;
    }
}

static bool stm32l4x5_irq_pending(Stm32l4x5UsartBaseState *s)
{
    return ((s->isr & R_ISR_WUF_MASK) && (s->cr3 & R_CR3_WUFIE_MASK))        ||
        ((s->isr & R_ISR_CMF_MASK) && (s->cr1 & R_CR1_CMIE_MASK))         ||
        ((s->isr & R_ISR_ABRF_MASK) && (s->cr1 & R_CR1_RXNEIE_MASK))      ||
        ((s->isr & R_ISR_EOBF_MASK) && (s->cr1 & R_CR1_EOBIE_MASK))       ||
        ((s->isr & R_ISR_RTOF_MASK) && (s->cr1 & R_CR1_RTOIE_MASK))       ||
        ((s->isr & R_ISR_CTSIF_MASK) && (s->cr3 & R_CR3_CTSIE_MASK))      ||
        ((s->isr & R_ISR_LBDF_MASK) && (s->cr2 & R_CR2_LBDIE_MASK))       ||
        ((s->isr & R_ISR_TXE_MASK) && (s->cr1 & R_CR1_TXEIE_MASK))        ||
        ((s->isr & R_ISR_TC_MASK) && (s->cr1 & R_CR1_TCIE_MASK))          ||
        ((s->isr & R_ISR_RXNE_MASK) && (s->cr1 & R_CR1_RXNEIE_MASK))      ||
        ((s->isr & R_ISR_IDLE_MASK) && (s->cr1 & R_CR1_IDLEIE_MASK))      ||
        ((s->isr & R_ISR_ORE_MASK) &&
            ((s->cr1 & R_CR1_RXNEIE_MASK) || (s->cr3 & R_CR3_EIE_MASK)))  ||
        /* TODO: Handle NF ? */
        ((s->isr & R_ISR_FE_MASK) && (s->cr3 & R_CR3_EIE_MASK))           ||
        ((s->isr & R_ISR_PE_MASK) && (s->cr1 & R_CR1_PEIE_MASK));
}

static void stm32l4x5_set_irq(Stm32l4x5UsartBaseState *s, bool pending)
{
    if (pending) {
        qemu_irq_raise(s->irq);
        trace_stm32l4x5_usart_irq_raised(s->isr);
    } else {
        qemu_irq_lower(s->irq);
        trace_stm32l4x5_usart_irq_lowered();
    }
}

static void stm32l4x5_update_irq(Stm32l4x5UsartBaseState *s)
{
    stm32l4x5_set_irq(s, stm32l4x5_irq_pending(s));
}

static int stm32l4x5_usart_base_can_receive(void *opaque)
{
    Stm32l4x5UsartBaseState *s = opaque;

    if (!(s->isr & R_ISR_RXNE_MASK)) {
        return 1;
    }

    return 0;
}

static void stm32l4x5_usart_base_receive(void *opaque, const uint8_t *buf,
                                         int size)
{
    Stm32l4x5UsartBaseState *s = opaque;

    if (!((s->cr1 & R_CR1_UE_MASK) && (s->cr1 & R_CR1_RE_MASK))) {
        trace_stm32l4x5_usart_receiver_not_enabled(
            FIELD_EX32(s->cr1, CR1, UE), FIELD_EX32(s->cr1, CR1, RE));
        return;
    }

    /* Check if overrun detection is enabled and if there is an overrun */
    if (!(s->cr3 & R_CR3_OVRDIS_MASK) && (s->isr & R_ISR_RXNE_MASK)) {
        /*
         * A character has been received while
         * the previous has not been read = Overrun.
         */
        s->isr |= R_ISR_ORE_MASK;
        trace_stm32l4x5_usart_overrun_detected(s->rdr, *buf);
    } else {
        /* No overrun */
        s->rdr = *buf;
        s->isr |= R_ISR_RXNE_MASK;
        trace_stm32l4x5_usart_rx(s->rdr);
    }

    stm32l4x5_update_irq(s);
}

/*
 * Try to send tx data, and arrange to be called back later if
 * we can't (ie the char backend is busy/blocking).
 */
static gboolean usart_transmit(void *do_not_use, GIOCondition cond,
                               void *opaque)
{
    Stm32l4x5UsartBaseState *s = STM32L4X5_USART_BASE(opaque);
    int ret;
    /* TODO: Handle 9 bits transmission */
    uint8_t ch = s->tdr;

    s->watch_tag = 0;

    if (!(s->cr1 & R_CR1_TE_MASK) || (s->isr & R_ISR_TXE_MASK)) {
        return G_SOURCE_REMOVE;
    }

    ret = qemu_chr_fe_write(&s->chr, &ch, 1);
    if (ret <= 0) {
        s->watch_tag = qemu_chr_fe_add_watch(&s->chr, G_IO_OUT | G_IO_HUP,
                                             usart_transmit, s);
        if (!s->watch_tag) {
            /*
             * Most common reason to be here is "no chardev backend":
             * just insta-drain the buffer, so the serial output
             * goes into a void, rather than blocking the guest.
             */
            goto buffer_drained;
        }
        /* Transmit pending */
        trace_stm32l4x5_usart_tx_pending();
        return G_SOURCE_REMOVE;
    }

buffer_drained:
    /* Character successfully sent */
    trace_stm32l4x5_usart_tx(ch);
    s->isr |= R_ISR_TC_MASK | R_ISR_TXE_MASK;
    stm32l4x5_update_irq(s);
    return G_SOURCE_REMOVE;
}

static void usart_cancel_transmit(Stm32l4x5UsartBaseState *s)
{
    g_clear_handle_id(&s->watch_tag, g_source_remove);
}

/* @presc_div divides the kernel clock before USARTDIV (STM32MP15 PRESC) */
static void stm32l4x5_update_params_div(Stm32l4x5UsartBaseState *s,
                                        unsigned int presc_div)
{
    int speed, parity, data_bits, stop_bits;
    uint32_t value, usart_div;
    QEMUSerialSetParams ssp;

    /* Select the parity type */
    if (s->cr1 & R_CR1_PCE_MASK) {
        if (s->cr1 & R_CR1_PS_MASK) {
            parity = 'O';
        } else {
            parity = 'E';
        }
    } else {
        parity = 'N';
    }

    /* Select the number of stop bits */
    switch (FIELD_EX32(s->cr2, CR2, STOP)) {
    case 0:
        stop_bits = 1;
        break;
    case 2:
        stop_bits = 2;
        break;
    default:
        qemu_log_mask(LOG_UNIMP,
            "UNIMPLEMENTED: fractionnal stop bits; CR2[13:12] = %u",
            FIELD_EX32(s->cr2, CR2, STOP));
        return;
    }

    /* Select the length of the word */
    switch ((FIELD_EX32(s->cr1, CR1, M1) << 1) | FIELD_EX32(s->cr1, CR1, M0)) {
    case 0:
        data_bits = 8;
        break;
    case 1:
        data_bits = 9;
        break;
    case 2:
        data_bits = 7;
        break;
    default:
        qemu_log_mask(LOG_GUEST_ERROR,
            "UNDEFINED: invalid word length, CR1.M = 0b11");
        return;
    }

    /* Select the baud rate */
    value = FIELD_EX32(s->brr, BRR, BRR);
    if (value < 16) {
        qemu_log_mask(LOG_GUEST_ERROR,
            "UNDEFINED: BRR less than 16: %u", value);
        return;
    }

    if (FIELD_EX32(s->cr1, CR1, OVER8) == 0) {
        /*
         * Oversampling by 16
         * BRR = USARTDIV
         */
        usart_div = value;
    } else {
        /*
         * Oversampling by 8
         * - BRR[2:0] = USARTDIV[3:0] shifted 1 bit to the right.
         * - BRR[3] must be kept cleared.
         * - BRR[15:4] = USARTDIV[15:4]
         * - The frequency is multiplied by 2
         */
        usart_div = ((value & 0xFFF0) | ((value & 0x0007) << 1)) / 2;
    }

    speed = clock_get_hz(s->clk) / presc_div / usart_div;

    ssp.speed     = speed;
    ssp.parity    = parity;
    ssp.data_bits = data_bits;
    ssp.stop_bits = stop_bits;

    qemu_chr_fe_ioctl(&s->chr, CHR_IOCTL_SERIAL_SET_PARAMS, &ssp);

    trace_stm32l4x5_usart_update_params(speed, parity, data_bits, stop_bits);
}

static void stm32l4x5_update_params(Stm32l4x5UsartBaseState *s)
{
    stm32l4x5_update_params_div(s, 1);
}

static void stm32l4x5_usart_base_reset_hold(Object *obj, ResetType type)
{
    Stm32l4x5UsartBaseState *s = STM32L4X5_USART_BASE(obj);

    s->cr1 = 0x00000000;
    s->cr2 = 0x00000000;
    s->cr3 = 0x00000000;
    s->brr = 0x00000000;
    s->gtpr = 0x00000000;
    s->rtor = 0x00000000;
    s->isr = 0x020000C0;
    s->rdr = 0x00000000;
    s->tdr = 0x00000000;

    usart_cancel_transmit(s);
    stm32l4x5_update_irq(s);
}

static void usart_update_rqr(Stm32l4x5UsartBaseState *s, uint32_t value)
{
    /* TXFRQ */
    /* Reset RXNE flag */
    if (value & R_RQR_RXFRQ_MASK) {
        s->isr &= ~R_ISR_RXNE_MASK;
    }
    /* MMRQ */
    /* SBKRQ */
    /* ABRRQ */
    stm32l4x5_update_irq(s);
}

static uint64_t stm32l4x5_usart_base_read(void *opaque, hwaddr addr,
                                     unsigned int size)
{
    Stm32l4x5UsartBaseState *s = opaque;
    uint64_t retvalue = 0;

    switch (addr) {
    case A_CR1:
        retvalue = s->cr1;
        break;
    case A_CR2:
        retvalue = s->cr2;
        break;
    case A_CR3:
        retvalue = s->cr3;
        break;
    case A_BRR:
        retvalue = FIELD_EX32(s->brr, BRR, BRR);
        break;
    case A_GTPR:
        retvalue = s->gtpr;
        break;
    case A_RTOR:
        retvalue = s->rtor;
        break;
    case A_RQR:
        /* RQR is a write only register */
        retvalue = 0x00000000;
        break;
    case A_ISR:
        retvalue = s->isr;
        break;
    case A_ICR:
        /* ICR is a clear register */
        retvalue = 0x00000000;
        break;
    case A_RDR:
        retvalue = FIELD_EX32(s->rdr, RDR, RDR);
        /* Reset RXNE flag */
        s->isr &= ~R_ISR_RXNE_MASK;
        stm32l4x5_update_irq(s);
        qemu_chr_fe_accept_input(&s->chr);
        break;
    case A_TDR:
        retvalue = FIELD_EX32(s->tdr, TDR, TDR);
        break;
    default:
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: Bad offset 0x%"HWADDR_PRIx"\n", __func__, addr);
        break;
    }

    trace_stm32l4x5_usart_read(addr, retvalue);

    return retvalue;
}

static void stm32l4x5_usart_base_write(void *opaque, hwaddr addr,
                                  uint64_t val64, unsigned int size)
{
    Stm32l4x5UsartBaseState *s = opaque;
    const uint32_t value = val64;

    trace_stm32l4x5_usart_write(addr, value);

    switch (addr) {
    case A_CR1:
        s->cr1 = value;
        stm32l4x5_update_params(s);
        stm32l4x5_update_isr(s);
        stm32l4x5_update_irq(s);
        return;
    case A_CR2:
        s->cr2 = value;
        stm32l4x5_update_params(s);
        return;
    case A_CR3:
        s->cr3 = value;
        return;
    case A_BRR:
        s->brr = value;
        stm32l4x5_update_params(s);
        return;
    case A_GTPR:
        s->gtpr = value;
        return;
    case A_RTOR:
        s->rtor = value;
        return;
    case A_RQR:
        usart_update_rqr(s, value);
        return;
    case A_ISR:
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: ISR is read only !\n", __func__);
        return;
    case A_ICR:
        /* Clear the status flags */
        s->isr &= ~value;
        stm32l4x5_update_irq(s);
        return;
    case A_RDR:
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: RDR is read only !\n", __func__);
        return;
    case A_TDR:
        s->tdr = value;
        s->isr &= ~R_ISR_TXE_MASK;
        usart_transmit(NULL, G_IO_OUT, s);
        return;
    default:
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: Bad offset 0x%"HWADDR_PRIx"\n", __func__, addr);
    }
}

static const MemoryRegionOps stm32l4x5_usart_base_ops = {
    .read = stm32l4x5_usart_base_read,
    .write = stm32l4x5_usart_base_write,
    .endianness = DEVICE_NATIVE_ENDIAN,
    .valid = {
        .max_access_size = 4,
        /*
         * Official STM32CubeL4 drivers use and require support for 16-bit
         * writes to UART registers for proper function despite datasheet
         * claims.
         */
        .min_access_size = 2,
        .unaligned = false
    },
    .impl = {
        .max_access_size = 4,
        .min_access_size = 4,
        .unaligned = false
    },
};

static const Property stm32l4x5_usart_base_properties[] = {
    DEFINE_PROP_CHR("chardev", Stm32l4x5UsartBaseState, chr),
};

static void stm32l4x5_usart_base_init(Object *obj)
{
    Stm32l4x5UsartBaseState *s = STM32L4X5_USART_BASE(obj);
    Stm32l4x5UsartBaseClass *bc = STM32L4X5_USART_BASE_GET_CLASS(obj);

    sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq);

    memory_region_init_io(&s->mmio, obj,
                          bc->mmio_ops ?: &stm32l4x5_usart_base_ops, s,
                          TYPE_STM32L4X5_USART_BASE, 0x400);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->mmio);

    s->clk = qdev_init_clock_in(DEVICE(s), "clk", NULL, s, 0);
}

static int stm32l4x5_usart_base_post_load(void *opaque, int version_id)
{
    Stm32l4x5UsartBaseState *s = (Stm32l4x5UsartBaseState *)opaque;

    stm32l4x5_update_params(s);
    return 0;
}

static const VMStateDescription vmstate_stm32l4x5_usart_base = {
    .name = TYPE_STM32L4X5_USART_BASE,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = stm32l4x5_usart_base_post_load,
    .fields = (VMStateField[]) {
        VMSTATE_UINT32(cr1, Stm32l4x5UsartBaseState),
        VMSTATE_UINT32(cr2, Stm32l4x5UsartBaseState),
        VMSTATE_UINT32(cr3, Stm32l4x5UsartBaseState),
        VMSTATE_UINT32(brr, Stm32l4x5UsartBaseState),
        VMSTATE_UINT32(gtpr, Stm32l4x5UsartBaseState),
        VMSTATE_UINT32(rtor, Stm32l4x5UsartBaseState),
        VMSTATE_UINT32(isr, Stm32l4x5UsartBaseState),
        VMSTATE_UINT32(rdr, Stm32l4x5UsartBaseState),
        VMSTATE_UINT32(tdr, Stm32l4x5UsartBaseState),
        VMSTATE_CLOCK(clk, Stm32l4x5UsartBaseState),
        VMSTATE_END_OF_LIST()
    }
};


static void stm32l4x5_usart_base_realize(DeviceState *dev, Error **errp)
{
    ERRP_GUARD();
    Stm32l4x5UsartBaseState *s = STM32L4X5_USART_BASE(dev);
    if (!clock_has_source(s->clk)) {
        error_setg(errp, "USART clock must be wired up by SoC code");
        return;
    }

    qemu_chr_fe_set_handlers(&s->chr, stm32l4x5_usart_base_can_receive,
                             stm32l4x5_usart_base_receive, NULL, NULL,
                             s, NULL, true);
}

static void stm32l4x5_usart_base_class_init(ObjectClass *klass,
                                            const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);

    rc->phases.hold = stm32l4x5_usart_base_reset_hold;
    device_class_set_props(dc, stm32l4x5_usart_base_properties);
    dc->realize = stm32l4x5_usart_base_realize;
    dc->vmsd = &vmstate_stm32l4x5_usart_base;
}

static void stm32l4x5_usart_class_init(ObjectClass *oc, const void *data)
{
    Stm32l4x5UsartBaseClass *subc = STM32L4X5_USART_BASE_CLASS(oc);

    subc->type = STM32L4x5_USART;
}

static void stm32l4x5_uart_class_init(ObjectClass *oc, const void *data)
{
    Stm32l4x5UsartBaseClass *subc = STM32L4X5_USART_BASE_CLASS(oc);

    subc->type = STM32L4x5_UART;
}

static void stm32l4x5_lpuart_class_init(ObjectClass *oc, const void *data)
{
    Stm32l4x5UsartBaseClass *subc = STM32L4X5_USART_BASE_CLASS(oc);

    subc->type = STM32L4x5_LPUART;
}

/*
 * STM32MP15 USART: reset and identification values (RM0436 53.8, and the
 * ST SVD except for HWCFGR1).  HWCFGR2 is 0x00000014 and HWCFGR1
 * 0x4011X11X (X = 1 for USARTx, 0 for UARTx) with 16-entry FIFOs; their
 * FIFO size fields follow the fifo-depth property here.
 */
#define STM32MP1_USART_ISR_RESET     0x000000C0
#define STM32MP1_USART_HWCFGR2_VALUE 0x00000010  /* CFG1 from fifo-depth */
#define STM32MP1_USART_HWCFGR1_VALUE 0x00110110  /* CFG8 from fifo-depth */
#define STM32MP1_USART_VERR_VALUE    0x00000023
#define STM32MP1_USART_IPIDR_VALUE   0x00130003
#define STM32MP1_USART_SIDR_VALUE    0xA3C5DD01
#define STM32MP1_USART_FIFO_DEPTH    16
#define STM32MP1_USART_FIFO_MAX      256

/* ICR bits whose ISR flag sits at the same position */
#define STM32MP1_ICR_SAME_POS \
    (R_ICR_WUCF_MASK | R_ICR_CMCF_MASK | R_ICR_UDRCF_MASK | \
     R_ICR_EOBCF_MASK | R_ICR_RTOCF_MASK | R_ICR_CTSCF_MASK | \
     R_ICR_LBDCF_MASK | R_ICR_TCCF_MASK | R_ICR_IDLECF_MASK | \
     R_ICR_ORECF_MASK | R_ICR_NCF_MASK | R_ICR_FECF_MASK | R_ICR_PECF_MASK)

/* ISR bits computed from the FIFO levels */
#define STM32MP1_ISR_LEVELS \
    (R_ISR_RXNE_MASK | R_ISR_TXE_MASK | R_ISR_RXFF_MASK | \
     R_ISR_RXFT_MASK | R_ISR_TXFT_MASK)

static bool stm32mp1_fifoen(Stm32mp1UsartState *s)
{
    return s->parent_obj.cr1 & R_CR1_FIFOEN_MASK;
}

/* The data register is a FIFO of one entry when FIFOEN is clear */
static uint32_t stm32mp1_depth(Stm32mp1UsartState *s)
{
    return stm32mp1_fifoen(s) ? s->fifo_depth : 1;
}

/*
 * The number of entries of a xxFTCFG threshold: 1/8, 1/4, 1/2, 3/4 and
 * 7/8 of the FIFO depth, then the whole FIFO (RXFIFO full, TXFIFO
 * empty).  The reserved values 6 and 7 act as the whole FIFO.
 */
static uint32_t stm32mp1_threshold(Stm32mp1UsartState *s, uint32_t cfg)
{
    static const uint8_t eighths[] = { 1, 2, 4, 6, 7, 8 };

    if (cfg >= ARRAY_SIZE(eighths)) {
        return s->fifo_depth;
    }
    return MAX(1, s->fifo_depth * eighths[cfg] / 8);
}

/* Recompute the FIFO level flags of the ISR */
static void stm32mp1_update_status(Stm32mp1UsartState *s)
{
    Stm32l4x5UsartBaseState *b = &s->parent_obj;
    uint32_t depth = stm32mp1_depth(s);
    uint32_t rx = fifo8_num_used(&s->rx_fifo);
    uint32_t tx = fifo8_num_used(&s->tx_fifo);
    uint32_t isr = b->isr & ~STM32MP1_ISR_LEVELS;

    if (rx) {
        isr |= R_ISR_RXNE_MASK;
    }
    if (tx < depth) {
        isr |= R_ISR_TXE_MASK;
    }
    /*
     * Simplification: RDR is not a separate stage after the RX FIFO, so
     * RXFF (and an overrun) come at fifo-depth received bytes instead of
     * fifo-depth + 1 (RM0436: the FIFO and RDR); the chardev holds the
     * input back while the FIFO is full, so no byte is lost.
     */
    if (stm32mp1_fifoen(s)) {
        if (rx >= depth) {
            isr |= R_ISR_RXFF_MASK;
        }
        if (rx >= stm32mp1_threshold(s, FIELD_EX32(b->cr3, CR3, RXFTCFG))) {
            isr |= R_ISR_RXFT_MASK;
        }
        if (tx < depth &&
            depth - tx >=
                stm32mp1_threshold(s, FIELD_EX32(b->cr3, CR3, TXFTCFG))) {
            isr |= R_ISR_TXFT_MASK;
        }
    }
    b->isr = isr;
    stm32l4x5_update_isr(b);
}

static void stm32mp1_update_irq(Stm32mp1UsartState *s)
{
    Stm32l4x5UsartBaseState *b = &s->parent_obj;

    stm32l4x5_set_irq(b, stm32l4x5_irq_pending(b) ||
        ((b->isr & R_ISR_TXFT_MASK) && (b->cr3 & R_CR3_TXFTIE_MASK)) ||
        ((b->isr & R_ISR_RXFT_MASK) && (b->cr3 & R_CR3_RXFTIE_MASK)) ||
        ((b->isr & R_ISR_TCBGT_MASK) && (b->cr3 & R_CR3_TCBGTIE_MASK)) ||
        ((b->isr & R_ISR_TXFE_MASK) && (b->cr1 & R_CR1_TXFEIE_MASK)) ||
        ((b->isr & R_ISR_RXFF_MASK) && (b->cr1 & R_CR1_RXFFIE_MASK)));
}

static void stm32mp1_update(Stm32mp1UsartState *s)
{
    stm32mp1_update_status(s);
    stm32mp1_update_irq(s);
}

static void stm32mp1_update_params(Stm32mp1UsartState *s)
{
    /* PRESC.PRESCALER: 0..11 divide by these, 12..15 by 256 */
    static const uint16_t div[] = { 1, 2, 4, 6, 8, 10, 12, 16, 32, 64,
                                    128, 256 };

    stm32l4x5_update_params_div(&s->parent_obj,
                                div[MIN(s->presc, ARRAY_SIZE(div) - 1)]);
}

static int stm32mp1_usart_can_receive(void *opaque)
{
    Stm32mp1UsartState *s = opaque;
    uint32_t used = fifo8_num_used(&s->rx_fifo);
    uint32_t depth = stm32mp1_depth(s);

    return used < depth ? depth - used : 0;
}

static void stm32mp1_usart_receive(void *opaque, const uint8_t *buf,
                                   int size)
{
    Stm32mp1UsartState *s = opaque;
    Stm32l4x5UsartBaseState *b = &s->parent_obj;
    uint32_t depth = stm32mp1_depth(s);
    bool got = false;
    int i;

    if (!((b->cr1 & R_CR1_UE_MASK) && (b->cr1 & R_CR1_RE_MASK))) {
        trace_stm32l4x5_usart_receiver_not_enabled(
            FIELD_EX32(b->cr1, CR1, UE), FIELD_EX32(b->cr1, CR1, RE));
        return;
    }

    for (i = 0; i < size; i++) {
        if (fifo8_num_used(&s->rx_fifo) >= depth) {
            /* The received character is lost */
            if (!(b->cr3 & R_CR3_OVRDIS_MASK)) {
                b->isr |= R_ISR_ORE_MASK;
            }
            trace_stm32l4x5_usart_overrun_detected(b->rdr, buf[i]);
            continue;
        }
        fifo8_push(&s->rx_fifo, buf[i]);
        trace_stm32l4x5_usart_rx(buf[i]);
        got = true;
    }

    /*
     * No baud rate timing: the line is idle as soon as a chunk from the
     * backend is in, so the receiver timeout expires at once.
     */
    if (got && (b->cr2 & R_CR2_RTOEN_MASK)) {
        b->isr |= R_ISR_RTOF_MASK;
    }
    stm32mp1_update(s);
}

/*
 * Send the TX FIFO to the backend, and arrange to be called back later
 * for what it does not take.
 */
static gboolean stm32mp1_usart_transmit(void *do_not_use, GIOCondition cond,
                                        void *opaque)
{
    Stm32mp1UsartState *s = opaque;
    Stm32l4x5UsartBaseState *b = &s->parent_obj;

    b->watch_tag = 0;

    if (!(b->cr1 & R_CR1_TE_MASK)) {
        return G_SOURCE_REMOVE;
    }

    while (!fifo8_is_empty(&s->tx_fifo)) {
        uint32_t len, i;
        const uint8_t *buf = fifo8_peek_bufptr(&s->tx_fifo,
                                               fifo8_num_used(&s->tx_fifo),
                                               &len);
        int ret = qemu_chr_fe_write(&b->chr, buf, len);

        if (ret <= 0) {
            b->watch_tag = qemu_chr_fe_add_watch(&b->chr,
                                                 G_IO_OUT | G_IO_HUP,
                                                 stm32mp1_usart_transmit, s);
            if (b->watch_tag) {
                trace_stm32l4x5_usart_tx_pending();
                goto out;
            }
            /* No backend: the output goes into a void */
            ret = len;
        }
        for (i = 0; i < ret; i++) {
            trace_stm32l4x5_usart_tx(buf[i]);
        }
        fifo8_drop(&s->tx_fifo, ret);
    }

    b->isr |= R_ISR_TC_MASK;
    if (stm32mp1_fifoen(s)) {
        b->isr |= R_ISR_TXFE_MASK;
    }
out:
    stm32mp1_update(s);
    return G_SOURCE_REMOVE;
}

static void stm32mp1_usart_kick_tx(Stm32mp1UsartState *s)
{
    if (!s->parent_obj.watch_tag && !fifo8_is_empty(&s->tx_fifo)) {
        stm32mp1_usart_transmit(NULL, G_IO_OUT, s);
    }
}

static uint64_t stm32mp1_usart_read(void *opaque, hwaddr addr,
                                    unsigned int size)
{
    Stm32mp1UsartState *s = opaque;
    Stm32l4x5UsartBaseState *b = &s->parent_obj;
    uint64_t retvalue;

    switch (addr) {
    case A_RDR:
        if (!fifo8_is_empty(&s->rx_fifo)) {
            b->rdr = fifo8_pop(&s->rx_fifo);
        }
        retvalue = FIELD_EX32(b->rdr, RDR, RDR);
        stm32mp1_update(s);
        qemu_chr_fe_accept_input(&b->chr);
        break;
    case A_PRESC:
        retvalue = s->presc;
        break;
    case A_HWCFGR2:
        retvalue = FIELD_DP32(STM32MP1_USART_HWCFGR2_VALUE, HWCFGR2, CFG1,
                              ctz32(s->fifo_depth));
        break;
    case A_HWCFGR1:
        retvalue = FIELD_DP32(STM32MP1_USART_HWCFGR1_VALUE, HWCFGR1, CFG8,
                              ctz32(s->fifo_depth));
        if (s->usart) {
            retvalue = FIELD_DP32(retvalue, HWCFGR1, CFG4, 1);
            retvalue = FIELD_DP32(retvalue, HWCFGR1, CFG1, 1);
        }
        break;
    case A_VERR:
        retvalue = STM32MP1_USART_VERR_VALUE;
        break;
    case A_IPIDR:
        retvalue = STM32MP1_USART_IPIDR_VALUE;
        break;
    case A_SIDR:
        retvalue = STM32MP1_USART_SIDR_VALUE;
        break;
    default:
        return stm32l4x5_usart_base_read(opaque, addr, size);
    }

    trace_stm32l4x5_usart_read(addr, retvalue);
    return retvalue;
}

static void stm32mp1_usart_write(void *opaque, hwaddr addr,
                                 uint64_t val64, unsigned int size)
{
    Stm32mp1UsartState *s = opaque;
    Stm32l4x5UsartBaseState *b = &s->parent_obj;
    const uint32_t value = val64;
    uint32_t old, clear;

    switch (addr) {
    case A_CR1:
        trace_stm32l4x5_usart_write(addr, value);
        old = b->cr1;
        b->cr1 = value;
        if ((old ^ value) & R_CR1_FIFOEN_MASK) {
            /* TXFE is a FIFO mode flag */
            if ((value & R_CR1_FIFOEN_MASK) &&
                fifo8_is_empty(&s->tx_fifo)) {
                b->isr |= R_ISR_TXFE_MASK;
            } else {
                b->isr &= ~R_ISR_TXFE_MASK;
            }
        }
        stm32mp1_update_params(s);
        stm32mp1_update(s);
        stm32mp1_usart_kick_tx(s);
        qemu_chr_fe_accept_input(&b->chr);
        return;
    case A_CR2:
        trace_stm32l4x5_usart_write(addr, value);
        b->cr2 = value;
        stm32mp1_update_params(s);
        return;
    case A_CR3:
        trace_stm32l4x5_usart_write(addr, value);
        b->cr3 = value;
        stm32mp1_update(s);
        return;
    case A_BRR:
        trace_stm32l4x5_usart_write(addr, value);
        b->brr = value;
        stm32mp1_update_params(s);
        return;
    case A_RQR:
        trace_stm32l4x5_usart_write(addr, value);
        if (value & R_RQR_RXFRQ_MASK) {
            fifo8_reset(&s->rx_fifo);
        }
        if ((value & R_RQR_TXFRQ_MASK) && stm32mp1_fifoen(s)) {
            usart_cancel_transmit(b);
            fifo8_reset(&s->tx_fifo);
            b->isr |= R_ISR_TXFE_MASK;
        }
        stm32mp1_update(s);
        qemu_chr_fe_accept_input(&b->chr);
        return;
    case A_ICR:
        trace_stm32l4x5_usart_write(addr, value);
        clear = value & STM32MP1_ICR_SAME_POS;
        if (value & R_ICR_TXFECF_MASK) {
            clear |= R_ISR_TXFE_MASK;
        }
        if (value & R_ICR_TCBGTCF_MASK) {
            clear |= R_ISR_TCBGT_MASK;
        }
        b->isr &= ~clear;
        stm32mp1_update(s);
        return;
    case A_TDR:
        trace_stm32l4x5_usart_write(addr, value);
        b->tdr = value;
        if (fifo8_num_used(&s->tx_fifo) >= stm32mp1_depth(s)) {
            qemu_log_mask(LOG_GUEST_ERROR,
                          "%s: TDR written with TXFNF/TXE clear, "
                          "0x%02x dropped\n", __func__, value & 0xff);
            return;
        }
        /* TODO: Handle 9 bits transmission */
        fifo8_push(&s->tx_fifo, value);
        b->isr &= ~(R_ISR_TC_MASK | R_ISR_TXFE_MASK);
        stm32mp1_update(s);
        stm32mp1_usart_kick_tx(s);
        return;
    case A_PRESC:
        trace_stm32l4x5_usart_write(addr, value);
        s->presc = FIELD_EX32(value, PRESC, PRESCALER);
        stm32mp1_update_params(s);
        return;
    case A_HWCFGR2:
    case A_HWCFGR1:
    case A_VERR:
    case A_IPIDR:
    case A_SIDR:
        trace_stm32l4x5_usart_write(addr, value);
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: register 0x%"HWADDR_PRIx" is read only\n",
                      __func__, addr);
        return;
    default:
        stm32l4x5_usart_base_write(opaque, addr, val64, size);
    }
}

static const MemoryRegionOps stm32mp1_usart_ops = {
    .read = stm32mp1_usart_read,
    .write = stm32mp1_usart_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .max_access_size = 4,
        .min_access_size = 2,
        .unaligned = false
    },
    .impl = {
        .max_access_size = 4,
        .min_access_size = 4,
        .unaligned = false
    },
};

static void stm32mp1_usart_reset_hold(Object *obj, ResetType type)
{
    Stm32mp1UsartState *s = STM32MP1_USART(obj);
    Stm32mp1UsartClass *c = STM32MP1_USART_GET_CLASS(obj);

    if (c->parent_phases.hold) {
        c->parent_phases.hold(obj, type);
    }
    s->parent_obj.isr = STM32MP1_USART_ISR_RESET;
    s->presc = 0;
    fifo8_reset(&s->rx_fifo);
    fifo8_reset(&s->tx_fifo);
    stm32mp1_update(s);
}

static void stm32mp1_usart_realize(DeviceState *dev, Error **errp)
{
    ERRP_GUARD();
    Stm32mp1UsartState *s = STM32MP1_USART(dev);
    Stm32mp1UsartClass *c = STM32MP1_USART_GET_CLASS(dev);

    if (s->fifo_depth < 8 || s->fifo_depth > STM32MP1_USART_FIFO_MAX ||
        !is_power_of_2(s->fifo_depth)) {
        error_setg(errp, "fifo-depth must be a power of 2 in 8..%d",
                   STM32MP1_USART_FIFO_MAX);
        return;
    }
    c->parent_realize(dev, errp);
    if (*errp) {
        return;
    }
    fifo8_create(&s->rx_fifo, s->fifo_depth);
    fifo8_create(&s->tx_fifo, s->fifo_depth);
    qemu_chr_fe_set_handlers(&s->parent_obj.chr, stm32mp1_usart_can_receive,
                             stm32mp1_usart_receive, NULL, NULL,
                             s, NULL, true);
}

static void stm32mp1_usart_unrealize(DeviceState *dev)
{
    Stm32mp1UsartState *s = STM32MP1_USART(dev);

    usart_cancel_transmit(&s->parent_obj);
    qemu_chr_fe_set_handlers(&s->parent_obj.chr, NULL, NULL, NULL, NULL,
                             NULL, NULL, true);
    fifo8_destroy(&s->rx_fifo);
    fifo8_destroy(&s->tx_fifo);
}

static bool stm32mp1_usart_fifo_valid(const Fifo8 *fifo)
{
    return fifo->num <= fifo->capacity && fifo->head < fifo->capacity;
}

static bool stm32mp1_usart_post_load(void *opaque, int version_id,
                                     Error **errp)
{
    Stm32mp1UsartState *s = opaque;
    Stm32l4x5UsartBaseState *b = &s->parent_obj;

    if (s->presc > R_PRESC_PRESCALER_MASK) {
        error_setg(errp, "%s: invalid PRESC 0x%" PRIx32,
                   TYPE_STM32MP1_USART, s->presc);
        return false;
    }
    if (!stm32mp1_usart_fifo_valid(&s->rx_fifo) ||
        !stm32mp1_usart_fifo_valid(&s->tx_fifo)) {
        error_setg(errp, "%s: invalid FIFO state (rx %" PRIu32 "@%" PRIu32
                   ", tx %" PRIu32 "@%" PRIu32 ", depth %" PRIu32 ")",
                   TYPE_STM32MP1_USART, s->rx_fifo.num, s->rx_fifo.head,
                   s->tx_fifo.num, s->tx_fifo.head, s->fifo_depth);
        return false;
    }
    stm32mp1_update_params(s);
    /* The FIFO level flags and the interrupt line follow the loaded state */
    stm32mp1_update(s);
    /* Resend what the source had not sent yet */
    if ((b->cr1 & R_CR1_TE_MASK) && !fifo8_is_empty(&s->tx_fifo) &&
        !b->watch_tag) {
        b->watch_tag = qemu_chr_fe_add_watch(&b->chr, G_IO_OUT | G_IO_HUP,
                                             stm32mp1_usart_transmit, s);
    }
    return true;
}

static const VMStateDescription vmstate_stm32mp1_usart = {
    .name = TYPE_STM32MP1_USART,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load_errp = stm32mp1_usart_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_STRUCT(parent_obj, Stm32mp1UsartState, 1,
                       vmstate_stm32l4x5_usart_base,
                       Stm32l4x5UsartBaseState),
        VMSTATE_UINT32(presc, Stm32mp1UsartState),
        VMSTATE_FIFO8(rx_fifo, Stm32mp1UsartState),
        VMSTATE_FIFO8(tx_fifo, Stm32mp1UsartState),
        VMSTATE_END_OF_LIST()
    }
};

static const Property stm32mp1_usart_properties[] = {
    DEFINE_PROP_UINT32("fifo-depth", Stm32mp1UsartState, fifo_depth,
                       STM32MP1_USART_FIFO_DEPTH),
    /* A USARTx instance (synchronous clock, smartcard); false for UARTx */
    DEFINE_PROP_BOOL("usart", Stm32mp1UsartState, usart, true),
};

static void stm32mp1_usart_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    ResettableClass *rc = RESETTABLE_CLASS(oc);
    Stm32l4x5UsartBaseClass *bc = STM32L4X5_USART_BASE_CLASS(oc);
    Stm32mp1UsartClass *c = STM32MP1_USART_CLASS(oc);

    bc->type = STM32MP15_USART;
    bc->mmio_ops = &stm32mp1_usart_ops;
    device_class_set_parent_realize(dc, stm32mp1_usart_realize,
                                    &c->parent_realize);
    dc->unrealize = stm32mp1_usart_unrealize;
    resettable_class_set_parent_phases(rc, NULL, stm32mp1_usart_reset_hold,
                                       NULL, &c->parent_phases);
    device_class_set_props(dc, stm32mp1_usart_properties);
    dc->vmsd = &vmstate_stm32mp1_usart;
}

static const TypeInfo stm32l4x5_usart_types[] = {
    {
        .name           = TYPE_STM32L4X5_USART_BASE,
        .parent         = TYPE_SYS_BUS_DEVICE,
        .instance_size  = sizeof(Stm32l4x5UsartBaseState),
        .instance_init  = stm32l4x5_usart_base_init,
        .class_size     = sizeof(Stm32l4x5UsartBaseClass),
        .class_init     = stm32l4x5_usart_base_class_init,
        .abstract       = true,
    }, {
        .name           = TYPE_STM32L4X5_USART,
        .parent         = TYPE_STM32L4X5_USART_BASE,
        .class_init     = stm32l4x5_usart_class_init,
    }, {
        .name           = TYPE_STM32L4X5_UART,
        .parent         = TYPE_STM32L4X5_USART_BASE,
        .class_init     = stm32l4x5_uart_class_init,
    }, {
        .name           = TYPE_STM32L4X5_LPUART,
        .parent         = TYPE_STM32L4X5_USART_BASE,
        .class_init     = stm32l4x5_lpuart_class_init,
    }, {
        .name           = TYPE_STM32MP1_USART,
        .parent         = TYPE_STM32L4X5_USART_BASE,
        .instance_size  = sizeof(Stm32mp1UsartState),
        .class_size     = sizeof(Stm32mp1UsartClass),
        .class_init     = stm32mp1_usart_class_init,
    }
};

DEFINE_TYPES(stm32l4x5_usart_types)
