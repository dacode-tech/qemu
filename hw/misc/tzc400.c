/*
 * Arm CoreLink TZC-400 TrustZone Address Space Controller
 *
 * The register interface follows the TZC-400 TRM, the STM32MP15x
 * integration (RM0436) and the Trusted Firmware-A driver; see
 * include/hw/misc/tzc400.h for the QEMU interface and the modelled
 * behaviour.
 *
 * The filter units use the IOMMU memory region pattern of tz-mpc.c: a
 * transaction whose 4 KiB granule is fully readable and writable for
 * its IOMMU index (the security world, and the NSAID of a non-secure
 * transaction) is translated straight to the downstream, so RAM stays
 * on the fast path and code can execute from it; any other transaction
 * goes to a per-filter "checked" region that checks the individual
 * access, forwards it if it is allowed and reports the failure
 * otherwise.  Every region bound is 4 KiB aligned, so the decision is
 * uniform within a granule.  Any register write that can change a
 * decision unmaps every translation of every filter.
 *
 * Lifecycle: realize validates the properties before it creates
 * anything.  Unrealize unmaps the sysbus regions defensively and
 * destroys the address spaces with address_space_destroy_free(): an RCU
 * reader may still hold a translation into them.  The translate and
 * checked paths cope with the address spaces being gone.  A vCPU that
 * has accessed a filter holds a TCG IOMMU notifier on its upstream
 * region, so, as with tz-mpc, the device must not be unrealized once
 * the guest has run (it is a sysbus device: no hot-unplug); unrealize
 * covers construction-time teardown.  The translate and checked paths
 * read the configuration without a lock, as tz-mpc does; a register
 * write runs under the BQL and invalidates the translations after it.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/log.h"
#include "qemu/host-utils.h"
#include "qapi/error.h"
#include "hw/core/sysbus.h"
#include "hw/core/irq.h"
#include "hw/core/registerfields.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "system/address-spaces.h"
#include "hw/misc/tzc400.h"

REG32(BUILD_CONFIG, 0x000)
    FIELD(BUILD_CONFIG, NO_OF_REGIONS, 0, 5)
    FIELD(BUILD_CONFIG, ADDRESS_WIDTH, 8, 6)
    FIELD(BUILD_CONFIG, NO_OF_FILTERS, 24, 2)
REG32(ACTION, 0x004)
    FIELD(ACTION, ERR, 0, 1)
    FIELD(ACTION, INT, 1, 1)
REG32(GATE_KEEPER, 0x008)
    FIELD(GATE_KEEPER, OPEN_REQUEST, 0, 4)
    FIELD(GATE_KEEPER, OPEN_STATUS, 16, 4)
REG32(SPECULATION_CTRL, 0x00c)
REG32(INT_STATUS, 0x010)
    FIELD(INT_STATUS, STATUS, 0, 4)
    FIELD(INT_STATUS, OVERRUN, 8, 4)
    FIELD(INT_STATUS, OVERLAP, 16, 4)
REG32(INT_CLEAR, 0x014)
REG32(FAIL_ADDRESS_LOW, 0x020)
REG32(FAIL_ADDRESS_HIGH, 0x024)
REG32(FAIL_CONTROL, 0x028)
    FIELD(FAIL_CONTROL, PRIVILEGE, 20, 1)
    FIELD(FAIL_CONTROL, NON_SECURE, 21, 1)
    FIELD(FAIL_CONTROL, DIRECTION, 24, 1)
REG32(FAIL_ID, 0x02c)
    FIELD(FAIL_ID, ID, 0, 11)       /* AXI ID width 11 (STM32MP15x) */
REG32(REGION_BASE_LOW, 0x100)
REG32(REGION_BASE_HIGH, 0x104)
REG32(REGION_TOP_LOW, 0x108)
REG32(REGION_TOP_HIGH, 0x10c)
REG32(REGION_ATTRIBUTES, 0x110)
    FIELD(REGION_ATTRIBUTES, F_EN, 0, 4)
    FIELD(REGION_ATTRIBUTES, S_RD_EN, 30, 1)
    FIELD(REGION_ATTRIBUTES, S_WR_EN, 31, 1)
REG32(REGION_ID_ACCESS, 0x114)
REG32(PID4, 0xfd0)
REG32(CID3, 0xffc)

#define TZC400_FILTER_STRIDE 0x10
#define TZC400_REGION_STRIDE 0x20
#define TZC400_GRANULE 0x1000ULL
#define TZC400_GRANULE_MASK (TZC400_GRANULE - 1)
#define TZC400_SEC_ATTR_MASK (R_REGION_ATTRIBUTES_S_RD_EN_MASK | \
                              R_REGION_ATTRIBUTES_S_WR_EN_MASK)

/* PID4..PID7, PID0..PID3, CID0..CID3: part 0x460, Arm JEP106 */
static const uint8_t tzc400_idregs[] = {
    0x04, 0x00, 0x00, 0x00,
    0x60, 0xb4, 0x2b, 0x00,
    0x0d, 0xf0, 0x05, 0xb1,
};

/* IOMMU index 0: secure; 1 + n: non-secure with NSAID n */
enum {
    TZC400_IDX_S = 0,
    TZC400_IDX_NS0 = 1,
    TZC400_NUM_INDEXES = 1 + 16,
};

static unsigned tzc400_nsaid(MemTxAttrs attrs)
{
    return attrs.requester_id & 0xf;
}

static unsigned tzc400_filters_mask(const TZC400State *s)
{
    return MAKE_64BIT_MASK(0, s->num_filters);
}

static void tzc400_irq_update(TZC400State *s)
{
    qemu_set_irq(s->irq, FIELD_EX32(s->action, ACTION, INT) &&
                 s->int_status != 0);
}

/*
 * The region that decides an access of filter @f at physical address
 * @pa: one of 1..num_regions-1 enabled on the filter that contains it,
 * otherwise region 0.  -1 when two or more such regions contain it (an
 * overlap, which fails the access).
 */
static int tzc400_match(const TZC400State *s, unsigned f, uint64_t pa)
{
    int match = 0;
    unsigned r;

    for (r = 1; r < s->num_regions; r++) {
        if (!(FIELD_EX32(s->region_attributes[r], REGION_ATTRIBUTES, F_EN) &
              (1U << f))) {
            continue;
        }
        if (pa < s->region_base[r] || pa > s->region_top[r]) {
            continue;
        }
        if (match) {
            return -1;
        }
        match = r;
    }
    return match;
}

static bool tzc400_region_allows(const TZC400State *s, unsigned r,
                                 bool secure, unsigned nsaid, bool is_write)
{
    uint32_t attr = s->region_attributes[r];

    if (secure) {
        return is_write ? FIELD_EX32(attr, REGION_ATTRIBUTES, S_WR_EN)
                        : FIELD_EX32(attr, REGION_ATTRIBUTES, S_RD_EN);
    }
    return s->region_id_access[r] & (1U << (nsaid + (is_write ? 16 : 0)));
}

static bool tzc400_gate_open(const TZC400State *s, unsigned f)
{
    return FIELD_EX32(s->gate_keeper, GATE_KEEPER, OPEN_REQUEST) & (1U << f);
}

/*
 * Unmap every translation of every filter: called on any change that
 * can change a decision (regions, gate keeper, reset).
 */
static void tzc400_invalidate(TZC400State *s)
{
    uint64_t size = memory_region_size(s->downstream);
    IOMMUTLBEvent event = {
        .type = IOMMU_NOTIFIER_UNMAP,
        .entry = {
            .target_as = &address_space_memory,
            .iova = 0,
            .translated_addr = 0,
            .addr_mask = size > (1ULL << 63) ? UINT64_MAX
                                             : pow2ceil(size) - 1,
            .perm = IOMMU_NONE,
        },
    };
    unsigned f;
    int idx;

    for (f = 0; f < s->num_filters; f++) {
        for (idx = 0; idx < TZC400_NUM_INDEXES; idx++) {
            memory_region_notify_iommu(&s->filter[f].upstream, idx, event);
        }
    }
}

/*
 * Record a failed access of filter @f at @pa in INT_STATUS and, for the
 * first one, in the FAIL_* registers; return the bus response.
 */
static MemTxResult tzc400_fail(TZC400State *s, unsigned f, uint64_t pa,
                               bool is_write, bool overlap, MemTxAttrs attrs)
{
    if (attrs.debug) {
        /*
         * A debugger access (gdbstub, monitor) is refused like any other
         * but leaves no trace: no FAIL_* record and no interrupt.
         */
        return FIELD_EX32(s->action, ACTION, ERR) ? MEMTX_DECODE_ERROR
                                                  : MEMTX_OK;
    }
    if (s->int_status & (1U << (R_INT_STATUS_STATUS_SHIFT + f))) {
        s->int_status |= 1U << (R_INT_STATUS_OVERRUN_SHIFT + f);
    } else {
        s->int_status |= 1U << (R_INT_STATUS_STATUS_SHIFT + f);
        s->fail_address[f] = pa;
        s->fail_control[f] =
            FIELD_DP32(0, FAIL_CONTROL, DIRECTION, is_write) |
            FIELD_DP32(0, FAIL_CONTROL, NON_SECURE, !attrs.secure) |
            FIELD_DP32(0, FAIL_CONTROL, PRIVILEGE, !attrs.user);
        s->fail_id[f] = FIELD_DP32(0, FAIL_ID, ID, attrs.requester_id);
    }
    if (overlap) {
        s->int_status |= 1U << (R_INT_STATUS_OVERLAP_SHIFT + f);
    }
    tzc400_irq_update(s);
    return FIELD_EX32(s->action, ACTION, ERR) ? MEMTX_DECODE_ERROR
                                              : MEMTX_OK;
}

/*
 * Check the access of @size bytes at downstream offset @addr through
 * filter @f: true if it may proceed, otherwise false with the response
 * in *@res.
 */
static bool tzc400_check(TZC400State *s, unsigned f, hwaddr addr,
                         unsigned size, bool is_write, MemTxAttrs attrs,
                         MemTxResult *res)
{
    uint64_t first = s->base_address + addr;
    uint64_t last = first + size - 1;
    uint64_t pa;

    if (!tzc400_gate_open(s, f)) {
        qemu_log_mask(LOG_GUEST_ERROR, "tzc400: %s at 0x%" PRIx64
                      " through filter %u whose gate keeper is closed "
                      "(the hardware stalls it)\n",
                      is_write ? "write" : "read", first, f);
        *res = MEMTX_DECODE_ERROR;
        return false;
    }
    /* an access may straddle two granules: both must allow it */
    for (pa = first; ; pa = last) {
        int r = tzc400_match(s, f, pa & s->addr_mask);

        if (r < 0) {
            *res = tzc400_fail(s, f, pa, is_write, true, attrs);
            return false;
        }
        if (!tzc400_region_allows(s, r, attrs.secure, tzc400_nsaid(attrs),
                                  is_write)) {
            *res = tzc400_fail(s, f, pa, is_write, false, attrs);
            return false;
        }
        if (pa == last || (first & ~TZC400_GRANULE_MASK) ==
                          (last & ~TZC400_GRANULE_MASK)) {
            break;
        }
    }
    return true;
}

static MemTxResult tzc400_checked_read(void *opaque, hwaddr addr,
                                       uint64_t *data, unsigned size,
                                       MemTxAttrs attrs)
{
    TZC400Filter *filter = opaque;
    TZC400State *s = filter->tzc;
    AddressSpace *as = qatomic_read(&s->downstream_as);
    MemTxResult res = MEMTX_OK;

    *data = 0;
    if (!as) {
        /* a stale flat view after the unrealize */
        return MEMTX_DECODE_ERROR;
    }
    if (!tzc400_check(s, filter->index, addr, size, false, attrs, &res)) {
        return res;
    }
    switch (size) {
    case 1:
        *data = address_space_ldub(as, addr, attrs, &res);
        break;
    case 2:
        *data = address_space_lduw_le(as, addr, attrs, &res);
        break;
    case 4:
        *data = address_space_ldl_le(as, addr, attrs, &res);
        break;
    case 8:
        *data = address_space_ldq_le(as, addr, attrs, &res);
        break;
    default:
        g_assert_not_reached();
    }
    return res;
}

static MemTxResult tzc400_checked_write(void *opaque, hwaddr addr,
                                        uint64_t data, unsigned size,
                                        MemTxAttrs attrs)
{
    TZC400Filter *filter = opaque;
    TZC400State *s = filter->tzc;
    AddressSpace *as = qatomic_read(&s->downstream_as);
    MemTxResult res = MEMTX_OK;

    if (!as) {
        return MEMTX_DECODE_ERROR;
    }
    if (!tzc400_check(s, filter->index, addr, size, true, attrs, &res)) {
        return res;
    }
    switch (size) {
    case 1:
        address_space_stb(as, addr, data, attrs, &res);
        break;
    case 2:
        address_space_stw_le(as, addr, data, attrs, &res);
        break;
    case 4:
        address_space_stl_le(as, addr, data, attrs, &res);
        break;
    case 8:
        address_space_stq_le(as, addr, data, attrs, &res);
        break;
    default:
        g_assert_not_reached();
    }
    return res;
}

static const MemoryRegionOps tzc400_checked_ops = {
    .read_with_attrs = tzc400_checked_read,
    .write_with_attrs = tzc400_checked_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 8,
    .impl.min_access_size = 1,
    .impl.max_access_size = 8,
};

static IOMMUTLBEntry tzc400_translate(IOMMUMemoryRegion *iommu,
                                      hwaddr addr, IOMMUAccessFlags flags,
                                      int iommu_idx)
{
    TZC400Filter *filter = container_of(iommu, TZC400Filter, upstream);
    TZC400State *s = filter->tzc;
    AddressSpace *das = qatomic_read(&s->downstream_as);
    AddressSpace *cas = qatomic_read(&filter->checked_as);
    bool secure = iommu_idx == TZC400_IDX_S;
    unsigned nsaid = secure ? 0 : iommu_idx - TZC400_IDX_NS0;
    IOMMUTLBEntry ret = {
        .iova = addr & ~TZC400_GRANULE_MASK,
        .translated_addr = addr & ~TZC400_GRANULE_MASK,
        .addr_mask = TZC400_GRANULE_MASK,
        .perm = IOMMU_RW,
    };
    int r;

    if (!das || !cas) {
        ret.target_as = &address_space_memory;
        ret.perm = IOMMU_NONE;
        return ret;
    }
    ret.target_as = cas;
    if (!tzc400_gate_open(s, filter->index)) {
        return ret;
    }
    r = tzc400_match(s, filter->index,
                     (s->base_address + addr) & s->addr_mask);
    if (r >= 0 && tzc400_region_allows(s, r, secure, nsaid, false) &&
        tzc400_region_allows(s, r, secure, nsaid, true)) {
        ret.target_as = das;
    }
    return ret;
}

static int tzc400_attrs_to_index(IOMMUMemoryRegion *iommu, MemTxAttrs attrs)
{
    /* unspecified attributes are non-secure, NSAID 0 */
    return attrs.secure ? TZC400_IDX_S
                        : TZC400_IDX_NS0 + (int)tzc400_nsaid(attrs);
}

static int tzc400_num_indexes(IOMMUMemoryRegion *iommu)
{
    return TZC400_NUM_INDEXES;
}

static uint32_t tzc400_region_reg_read(TZC400State *s, unsigned r,
                                       hwaddr reg)
{
    switch (reg) {
    case A_REGION_BASE_LOW:
        return extract64(s->region_base[r], 0, 32);
    case A_REGION_BASE_HIGH:
        return extract64(s->region_base[r], 32, 32);
    case A_REGION_TOP_LOW:
        return extract64(s->region_top[r], 0, 32);
    case A_REGION_TOP_HIGH:
        return extract64(s->region_top[r], 32, 32);
    case A_REGION_ATTRIBUTES:
        return s->region_attributes[r];
    case A_REGION_ID_ACCESS:
        return s->region_id_access[r];
    default:
        qemu_log_mask(LOG_GUEST_ERROR, "tzc400: read of a reserved region "
                      "register\n");
        return 0;
    }
}

static void tzc400_region_reg_write(TZC400State *s, unsigned r, hwaddr reg,
                                    uint32_t value)
{
    uint64_t hi_mask = s->addr_mask >> 32;

    if (r == 0 && reg != A_REGION_ATTRIBUTES && reg != A_REGION_ID_ACCESS) {
        qemu_log_mask(LOG_GUEST_ERROR, "tzc400: region 0 base and top "
                      "are fixed\n");
        return;
    }
    switch (reg) {
    case A_REGION_BASE_LOW:
        s->region_base[r] = deposit64(s->region_base[r], 0, 32,
                                      value & ~TZC400_GRANULE_MASK);
        break;
    case A_REGION_BASE_HIGH:
        s->region_base[r] = deposit64(s->region_base[r], 32, 32,
                                      value & hi_mask);
        break;
    case A_REGION_TOP_LOW:
        s->region_top[r] = deposit64(s->region_top[r], 0, 32,
                                     value | TZC400_GRANULE_MASK);
        break;
    case A_REGION_TOP_HIGH:
        s->region_top[r] = deposit64(s->region_top[r], 32, 32,
                                     value & hi_mask);
        break;
    case A_REGION_ATTRIBUTES:
        if (r == 0) {
            /* region 0 is enabled on every filter */
            s->region_attributes[r] = (value & TZC400_SEC_ATTR_MASK) |
                                      tzc400_filters_mask(s);
        } else {
            s->region_attributes[r] = (value & TZC400_SEC_ATTR_MASK) |
                                      (value & tzc400_filters_mask(s));
        }
        break;
    case A_REGION_ID_ACCESS:
        s->region_id_access[r] = value;
        break;
    default:
        qemu_log_mask(LOG_GUEST_ERROR, "tzc400: write to reserved region "
                      "register\n");
        return;
    }
    tzc400_invalidate(s);
}

static MemTxResult tzc400_reg_read(void *opaque, hwaddr addr,
                                   uint64_t *data, unsigned size,
                                   MemTxAttrs attrs)
{
    TZC400State *s = TZC400(opaque);
    hwaddr filter_end = A_FAIL_ADDRESS_LOW +
                        s->num_filters * TZC400_FILTER_STRIDE;
    hwaddr region_end = A_REGION_BASE_LOW +
                        s->num_regions * TZC400_REGION_STRIDE;
    unsigned shift = (addr & 3) * 8;
    uint32_t r = 0;

    *data = 0;
    if (!attrs.secure) {
        qemu_log_mask(LOG_GUEST_ERROR, "tzc400: non-secure read of "
                      "offset 0x%" HWADDR_PRIx "\n", addr);
        return MEMTX_ERROR;
    }

    /*
     * A byte or halfword read returns its lanes of the word (the
     * OP-TEE driver reads the ID registers by bytes).
     */
    addr &= ~(hwaddr)3;
    switch (addr) {
    case A_BUILD_CONFIG:
        r = FIELD_DP32(r, BUILD_CONFIG, NO_OF_REGIONS, s->num_regions - 1);
        r = FIELD_DP32(r, BUILD_CONFIG, ADDRESS_WIDTH, s->addr_width - 1);
        r = FIELD_DP32(r, BUILD_CONFIG, NO_OF_FILTERS, s->num_filters - 1);
        break;
    case A_ACTION:
        r = s->action;
        break;
    case A_GATE_KEEPER:
        /* a request takes effect at once: the status follows it */
        r = s->gate_keeper |
            FIELD_DP32(0, GATE_KEEPER, OPEN_STATUS,
                       FIELD_EX32(s->gate_keeper, GATE_KEEPER,
                                  OPEN_REQUEST));
        break;
    case A_SPECULATION_CTRL:
        r = s->speculation_ctrl;
        break;
    case A_INT_STATUS:
        r = s->int_status;
        break;
    case A_INT_CLEAR:
        break;
    case A_PID4 ... A_CID3:
        r = tzc400_idregs[(addr - A_PID4) / 4];
        break;
    default:
        if (addr >= A_FAIL_ADDRESS_LOW && addr < filter_end) {
            unsigned f = (addr - A_FAIL_ADDRESS_LOW) / TZC400_FILTER_STRIDE;

            switch ((addr - A_FAIL_ADDRESS_LOW) % TZC400_FILTER_STRIDE) {
            case 0x0:
                r = extract64(s->fail_address[f], 0, 32);
                break;
            case 0x4:
                r = extract64(s->fail_address[f], 32, 32);
                break;
            case 0x8:
                r = s->fail_control[f];
                break;
            case 0xc:
                r = s->fail_id[f];
                break;
            }
        } else if (addr >= A_REGION_BASE_LOW && addr < region_end) {
            unsigned rn = (addr - A_REGION_BASE_LOW) / TZC400_REGION_STRIDE;

            r = tzc400_region_reg_read(s, rn, A_REGION_BASE_LOW +
                                       (addr - A_REGION_BASE_LOW) %
                                       TZC400_REGION_STRIDE);
        } else {
            qemu_log_mask(LOG_GUEST_ERROR, "tzc400: read of bad offset "
                          "0x%" HWADDR_PRIx "\n", addr);
        }
        break;
    }
    *data = extract32(r, shift, size * 8);
    return MEMTX_OK;
}

static MemTxResult tzc400_reg_write(void *opaque, hwaddr addr,
                                    uint64_t data, unsigned size,
                                    MemTxAttrs attrs)
{
    TZC400State *s = TZC400(opaque);
    hwaddr region_end = A_REGION_BASE_LOW +
                        s->num_regions * TZC400_REGION_STRIDE;
    uint32_t value = data;
    unsigned f;

    if (!attrs.secure) {
        qemu_log_mask(LOG_GUEST_ERROR, "tzc400: non-secure write of "
                      "offset 0x%" HWADDR_PRIx "\n", addr);
        return MEMTX_ERROR;
    }
    if (size != 4) {
        qemu_log_mask(LOG_GUEST_ERROR, "tzc400: %u-byte write of offset "
                      "0x%" HWADDR_PRIx "\n", size, addr);
        return MEMTX_DECODE_ERROR;
    }

    switch (addr) {
    case A_ACTION:
        s->action = value & (R_ACTION_ERR_MASK | R_ACTION_INT_MASK);
        tzc400_irq_update(s);
        break;
    case A_GATE_KEEPER:
        s->gate_keeper = value & tzc400_filters_mask(s);
        tzc400_invalidate(s);
        break;
    case A_SPECULATION_CTRL:
        s->speculation_ctrl = value & 0x3;
        break;
    case A_INT_CLEAR:
        for (f = 0; f < s->num_filters; f++) {
            if (value & (1U << f)) {
                s->int_status &= ~((1U << (R_INT_STATUS_STATUS_SHIFT + f)) |
                                   (1U << (R_INT_STATUS_OVERRUN_SHIFT + f)) |
                                   (1U << (R_INT_STATUS_OVERLAP_SHIFT + f)));
            }
        }
        tzc400_irq_update(s);
        break;
    default:
        if (addr >= A_REGION_BASE_LOW && addr < region_end) {
            unsigned rn = (addr - A_REGION_BASE_LOW) / TZC400_REGION_STRIDE;

            tzc400_region_reg_write(s, rn, A_REGION_BASE_LOW +
                                    (addr - A_REGION_BASE_LOW) %
                                    TZC400_REGION_STRIDE, value);
        } else {
            qemu_log_mask(LOG_GUEST_ERROR, "tzc400: write to read-only or "
                          "bad offset 0x%" HWADDR_PRIx "\n", addr);
        }
        break;
    }
    return MEMTX_OK;
}

static const MemoryRegionOps tzc400_reg_ops = {
    .read_with_attrs = tzc400_reg_read,
    .write_with_attrs = tzc400_reg_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    /* aligned byte/halfword reads; writes by words only */
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .impl.min_access_size = 1,
    .impl.max_access_size = 4,
};

static void tzc400_reset_enter(Object *obj, ResetType type)
{
    TZC400State *s = TZC400(obj);
    unsigned r;

    s->action = 0;
    s->gate_keeper = 0;
    s->speculation_ctrl = 0;
    s->int_status = 0;
    memset(s->fail_address, 0, sizeof(s->fail_address));
    memset(s->fail_control, 0, sizeof(s->fail_control));
    memset(s->fail_id, 0, sizeof(s->fail_id));
    for (r = 0; r < TZC400_MAX_REGIONS; r++) {
        s->region_base[r] = 0;
        s->region_top[r] = TZC400_GRANULE_MASK;
        s->region_attributes[r] = 0;
        s->region_id_access[r] = 0;
    }
    /* region 0 covers the whole space on every filter, no access */
    s->region_top[0] = s->addr_mask;
    s->region_attributes[0] = tzc400_filters_mask(s);
}

static void tzc400_reset_hold(Object *obj, ResetType type)
{
    TZC400State *s = TZC400(obj);

    tzc400_irq_update(s);
    if (s->downstream_as) {
        tzc400_invalidate(s);
    }
}

static void tzc400_init(Object *obj)
{
    TZC400State *s = TZC400(obj);

    sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq);
}

static void tzc400_realize(DeviceState *dev, Error **errp)
{
    TZC400State *s = TZC400(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);
    Object *obj = OBJECT(dev);
    uint64_t size;
    unsigned f;

    if (s->downstream_as) {
        error_setg(errp, "tzc400: is not realized again");
        return;
    }
    if (!s->downstream) {
        error_setg(errp, "tzc400: the 'downstream' link is not set");
        return;
    }
    if (s->num_filters < 1 || s->num_filters > TZC400_MAX_FILTERS) {
        error_setg(errp, "tzc400: 'num-filters' must be 1 to %d",
                   TZC400_MAX_FILTERS);
        return;
    }
    if (s->num_regions < 1 || s->num_regions > TZC400_MAX_REGIONS) {
        error_setg(errp, "tzc400: 'num-regions' must be 1 to %d",
                   TZC400_MAX_REGIONS);
        return;
    }
    if (s->addr_width < 32 || s->addr_width > 64) {
        error_setg(errp, "tzc400: 'addr-width' must be 32 to 64");
        return;
    }
    s->addr_mask = MAKE_64BIT_MASK(0, s->addr_width);
    size = memory_region_size(s->downstream);
    if (!size || (size & TZC400_GRANULE_MASK) ||
        (s->base_address & TZC400_GRANULE_MASK) ||
        s->base_address > s->addr_mask ||
        size - 1 > s->addr_mask - s->base_address) {
        error_setg(errp, "tzc400: the downstream (0x%" PRIx64 " bytes at "
                   "'base-address' 0x%" PRIx64 ") must be 4 KiB aligned "
                   "and within the address width", size, s->base_address);
        return;
    }

    memory_region_init_io(&s->regs, obj, &tzc400_reg_ops, s,
                          "tzc400-regs", 0x1000);
    sysbus_init_mmio(sbd, &s->regs);
    for (f = 0; f < s->num_filters; f++) {
        TZC400Filter *filter = &s->filter[f];
        g_autofree char *up = g_strdup_printf("tzc400-filter%u", f);
        g_autofree char *chk = g_strdup_printf("tzc400-filter%u-checked", f);

        filter->tzc = s;
        filter->index = f;
        memory_region_init_iommu(&filter->upstream, sizeof(filter->upstream),
                                 TYPE_TZC400_IOMMU_MEMORY_REGION, obj, up,
                                 size);
        sysbus_init_mmio(sbd, MEMORY_REGION(&filter->upstream));
        memory_region_init_io(&filter->checked, obj, &tzc400_checked_ops,
                              filter, chk, size);
        filter->checked_as = g_new0(AddressSpace, 1);
        address_space_init(filter->checked_as, &filter->checked, chk);
    }
    s->downstream_as = g_new0(AddressSpace, 1);
    address_space_init(s->downstream_as, s->downstream,
                       "tzc400-downstream");
}

static void tzc400_unrealize(DeviceState *dev)
{
    TZC400State *s = TZC400(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);
    AddressSpace *as;
    int i;

    for (i = 0; i < sbd->num_mmio; i++) {
        MemoryRegion *mr = sbd->mmio[i].memory;

        if (mr && mr->container) {
            memory_region_del_subregion(mr->container, mr);
            sbd->mmio[i].addr = -1;
        }
    }
    for (i = 0; i < s->num_filters; i++) {
        as = s->filter[i].checked_as;
        qatomic_set(&s->filter[i].checked_as, NULL);
        if (as) {
            address_space_destroy_free(as);
        }
    }
    as = s->downstream_as;
    qatomic_set(&s->downstream_as, NULL);
    if (as) {
        address_space_destroy_free(as);
    }
}

static const VMStateDescription tzc400_vmstate = {
    .name = TYPE_TZC400,
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(action, TZC400State),
        VMSTATE_UINT32(gate_keeper, TZC400State),
        VMSTATE_UINT32(speculation_ctrl, TZC400State),
        VMSTATE_UINT32(int_status, TZC400State),
        VMSTATE_UINT64_ARRAY(fail_address, TZC400State, TZC400_MAX_FILTERS),
        VMSTATE_UINT32_ARRAY(fail_control, TZC400State, TZC400_MAX_FILTERS),
        VMSTATE_UINT32_ARRAY(fail_id, TZC400State, TZC400_MAX_FILTERS),
        VMSTATE_UINT64_ARRAY(region_base, TZC400State, TZC400_MAX_REGIONS),
        VMSTATE_UINT64_ARRAY(region_top, TZC400State, TZC400_MAX_REGIONS),
        VMSTATE_UINT32_ARRAY(region_attributes, TZC400State,
                             TZC400_MAX_REGIONS),
        VMSTATE_UINT32_ARRAY(region_id_access, TZC400State,
                             TZC400_MAX_REGIONS),
        VMSTATE_END_OF_LIST()
    }
};

static const Property tzc400_properties[] = {
    DEFINE_PROP_LINK("downstream", TZC400State, downstream,
                     TYPE_MEMORY_REGION, MemoryRegion *),
    DEFINE_PROP_UINT64("base-address", TZC400State, base_address, 0),
    DEFINE_PROP_UINT32("num-filters", TZC400State, num_filters, 2),
    DEFINE_PROP_UINT32("num-regions", TZC400State, num_regions, 9),
    DEFINE_PROP_UINT32("addr-width", TZC400State, addr_width, 32),
};

static void tzc400_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    ResettableClass *rc = RESETTABLE_CLASS(oc);

    dc->desc = "Arm CoreLink TZC-400 TrustZone Address Space Controller";
    dc->realize = tzc400_realize;
    dc->unrealize = tzc400_unrealize;
    dc->vmsd = &tzc400_vmstate;
    device_class_set_props(dc, tzc400_properties);
    rc->phases.enter = tzc400_reset_enter;
    rc->phases.hold = tzc400_reset_hold;
}

static void tzc400_iommu_memory_region_class_init(ObjectClass *oc,
                                                  const void *data)
{
    IOMMUMemoryRegionClass *imrc = IOMMU_MEMORY_REGION_CLASS(oc);

    imrc->translate = tzc400_translate;
    imrc->attrs_to_index = tzc400_attrs_to_index;
    imrc->num_indexes = tzc400_num_indexes;
}

static const TypeInfo tzc400_types[] = {
    {
        .name = TYPE_TZC400,
        .parent = TYPE_SYS_BUS_DEVICE,
        .instance_size = sizeof(TZC400State),
        .instance_init = tzc400_init,
        .class_init = tzc400_class_init,
    }, {
        .name = TYPE_TZC400_IOMMU_MEMORY_REGION,
        .parent = TYPE_IOMMU_MEMORY_REGION,
        .class_init = tzc400_iommu_memory_region_class_init,
    },
};

DEFINE_TYPES(tzc400_types)
