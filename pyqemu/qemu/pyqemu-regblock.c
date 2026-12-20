/*
 * The pyqemu-regblock device type: the generic SVD-backed register
 * block (U257) of the svd_stub implementation
 *
 * One generic sysbus device type, registered once with the shared core;
 * the register layout of each instance comes from a construction-time
 * descriptor (pyqemu-regblock.h, built by pyqemu.regblock from the
 * frozen IR: OC4-B, D18).  All state is per instance (D1): the
 * descriptor copy, the RegisterInfo/RegisterAccessInfo tables, the
 * backing storage, the uncovered-access counters and the warning sink's
 * suppression state.  The class only
 * saves the parent's reset phases, once, in class_init.
 *
 * Register API (include/hw/core/register.h): every register is a
 * RegisterInfo with its own RegisterAccessInfo (name, reset, ro, w1c,
 * cor, addr) and backing storage of its width (OC1-A: stateful).  A
 * guest access runs register_read()/register_write() with the read or
 * write enable mask of the accessed byte lanes, and reset runs
 * register_reset().  register_init_block*() and register_read_memory()/
 * register_write_memory() are not used: they need one data size for the
 * whole block (and have no 16-bit variant), and match an access only at
 * a register's exact address with the lanes counted from bit 0.  The
 * lookup here takes any access that lies inside one register, with the
 * lanes of its endianness, as pyqemu.overrides.RegisterDispatcher does;
 * write-only bits read as 0 (the Register API has no such mask).
 *
 * Uncovered accesses (D3, OC2, qemu:U259): every access that hits no
 * register goes through prb_uncovered(), which counts it per device
 * and passes it to prb_warn(), the rate-limited LOG_GUEST_ERROR sink.
 * The sink groups by format string (PRB_FMT_UNCOVERED_*, the key, never
 * the expanded text or the address); below the rate it logs exactly as
 * before, above it it logs the first and last message of the group with
 * the suppressed and total counts (policy at PRB_WARN_BURST).  Its state
 * is per device (PyqemuRegBlock.warn and its exit notifier, D1) and
 * holds no allocation.
 *
 * Migration (OC7-A, qemu:U261): the vmsd prb_vmstate migrates the
 * register state, the one typed array per register width (data8/16/32/
 * 64, VMSTATE_VARRAY_UINT32 over the counts n8/16/32/64, in register
 * offset order), behind a descriptor check: the SHA-256 fingerprint of
 * the descriptor (prb_fingerprint()) goes first, and a destination whose
 * own fingerprint differs refuses the stream before any register value
 * is read, so a block of another layout is never mis-restored.  Reset
 * stays register_reset(); the uncovered-access counters and the OC2
 * sink are host-side diagnostics and do not migrate.
 *
 * Attachment point for the follow-on debt (not implemented here):
 * - qemu:U266, the OC6-B per-register/field Python hooks: a register
 *   with PYQEMU_REG_HOOKED would get the RegisterAccessInfo pre_write/
 *   post_write/post_read callbacks (and a check in prb_read() for a
 *   "before" read hook).  This version refuses the flag: every
 *   RegisterAccessInfo has NULL callbacks, so no access calls out of the
 *   Register API and no Python runs.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/log.h"
#include "qemu/main-loop.h"
#include "qemu/timer.h"
#include "qom/object.h"
#include "hw/core/qdev.h"
#include "hw/core/register.h"
#include "hw/core/resettable.h"
#include "hw/core/sysbus.h"
#include "migration/qemu-file-types.h"
#include "migration/vmstate.h"
#include "qemu/bswap.h"
#include "system/memory.h"
#include "system/system.h"
#include "pyqemu-regblock.h"

OBJECT_DECLARE_TYPE(PyqemuRegBlock, PyqemuRegBlockClass, PYQEMU_REGBLOCK)

/* The U259 grouping keys: format strings, not expanded messages. */
#define PRB_FMT_UNCOVERED_READ \
    "%s: read of %u bytes at 0x%" HWADDR_PRIx " hits no register\n"
#define PRB_FMT_UNCOVERED_WRITE \
    "%s: write of %u bytes at 0x%" HWADDR_PRIx " hits no register " \
    "(value 0x%" PRIx64 ")\n"

/*
 * The sink's key: one value per format string above, so a group is
 * one format string; prb_warn_log() maps each back to its literal, which
 * -Wformat checks at the call.
 */
typedef enum PrbWarnKey {
    PRB_WARN_READ,              /* PRB_FMT_UNCOVERED_READ */
    PRB_WARN_WRITE,             /* PRB_FMT_UNCOVERED_WRITE */
    PRB_WARN_NKEYS
} PrbWarnKey;

/*
 * The OC2 sink's policy (U259, signed 2026-12-20): per device and per
 * format string, the normal path logs at most PRB_WARN_BURST messages
 * in a window of PRB_WARN_WINDOW_NS of host time (QEMU_CLOCK_REALTIME);
 * the window starts at its first message.  Past that budget a group
 * logs, in full, only its first message (with a notice) and its last
 * message (with the counts, if any was suppressed).  The next message
 * of that format in the window starts the group: it is logged,
 * followed by PRB_FMT_RATE_LIMITED; later ones are only counted, and
 * the arguments of the last are kept.  The group ends at the first
 * message of the format after the window (which then opens a new
 * window and is logged in full), at device reset (which also restarts
 * the window), at unrealize, at finalize and at QEMU exit (an exit
 * notifier).  At its end, a group of two or more messages logs its last
 * message, and a group of three or more then logs PRB_FMT_SUPPRESSED:
 * the suppressed messages (the group minus its first and last), the
 * group's size, and the per-device count of the format (as
 * pyqemu_regblock_stats() reports it) right after the group's last
 * message, so a message that ends a group by the window is not
 * included.  Every group ends once: a later end logs nothing.
 */
#define PRB_WARN_BURST 10
#define PRB_WARN_WINDOW_NS NANOSECONDS_PER_SECOND
#define PRB_FMT_RATE_LIMITED \
    "%s: more than %u similar messages per second; suppressing\n"
#define PRB_FMT_SUPPRESSED \
    "%s: %" PRIu64 " similar messages suppressed (%" PRIu64 " in the " \
    "group, %" PRIu64 " in total)\n"

/* The descriptor fingerprint: a SHA-256 digest (U261) */
#define PRB_FP_LEN 32
/* its input starts with this tag; a change of the input renames it */
#define PRB_FP_TAG "pyqemu-regblock descriptor v1"

typedef struct PyqemuReg {
    RegisterInfo info;
    RegisterAccessInfo access;
    /* write-only bits: read as 0 */
    uint64_t wo;
    unsigned nbytes;
    char *name;
} PyqemuReg;

/* The OC2 sink's state of one format string (U259) */
typedef struct PrbWarnGroup {
    /* the current window: its start and the messages logged in full */
    int64_t window_start;
    unsigned in_window;
    /*
     * the suppressed group: its messages (0: none), the arguments of
     * its last message and the format's per-device count after it
     */
    uint64_t count;
    unsigned size;
    hwaddr addr;
    uint64_t value;
    uint64_t total;
} PrbWarnGroup;

struct PyqemuRegBlockClass {
    SysBusDeviceClass parent_class;

    /* set once in class_init */
    ResettablePhases parent_phases;
};

struct PyqemuRegBlock {
    SysBusDevice parent_obj;

    MemoryRegion mr;
    /* per-instance copy: memory_region_init_io() keeps the pointer */
    MemoryRegionOps ops;
    /* the region name (block id) and the log prefix (device id) */
    char *name;
    char *prefix;
    uint64_t size;
    bool big_endian;
    bool configured;
    bool regions_init;

    /* sorted by offset, non-overlapping */
    PyqemuReg *regs;
    unsigned nregs;
    /* descriptor index -> regs[] index, for peek */
    unsigned *order;

    /*
     * OC1-A backing storage, one typed array per width, each in register
     * offset order; allocated once by configure (never by a migration
     * load: RegisterInfo.data points into them) and migrated (U261)
     */
    uint8_t *data8;
    uint16_t *data16;
    uint32_t *data32;
    uint64_t *data64;
    uint32_t n8, n16, n32, n64;
    /* the descriptor fingerprint, set by configure (U261) */
    uint8_t fp[PRB_FP_LEN];

    /* D3 warn-not-fault totals (U259) */
    uint64_t uncovered_reads;
    uint64_t uncovered_writes;
    /* OC2 rate-limited sink state, one group per format string (U259) */
    PrbWarnGroup warn[PRB_WARN_NKEYS];
    /* ends the open groups at QEMU exit; added from realize on */
    Notifier exit;
    bool exit_added;
};

/* The register that holds [addr, addr + size), or NULL. */
static PyqemuReg *prb_find(PyqemuRegBlock *p, hwaddr addr, unsigned size)
{
    unsigned lo = 0, hi = p->nregs;
    PyqemuReg *r;

    /* the last register whose offset is <= addr */
    while (lo < hi) {
        unsigned mid = lo + (hi - lo) / 2;

        if (p->regs[mid].access.addr <= addr) {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    if (!lo) {
        return NULL;
    }
    r = &p->regs[lo - 1];
    if (addr - r->access.addr >= r->nbytes ||
        size > r->nbytes - (addr - r->access.addr)) {
        return NULL;
    }
    return r;
}

/* The shift of the lowest accessed bit inside @r. */
static unsigned prb_shift(PyqemuRegBlock *p, PyqemuReg *r, hwaddr addr,
                          unsigned size)
{
    unsigned rel = addr - r->access.addr;

    return 8 * (p->big_endian ? r->nbytes - rel - size : rel);
}

static void prb_warn_log(PyqemuRegBlock *p, PrbWarnKey key, unsigned size,
                         hwaddr addr, uint64_t value)
{
    switch (key) {
    case PRB_WARN_READ:
        qemu_log_mask(LOG_GUEST_ERROR, PRB_FMT_UNCOVERED_READ, p->prefix,
                      size, addr);
        break;
    case PRB_WARN_WRITE:
        qemu_log_mask(LOG_GUEST_ERROR, PRB_FMT_UNCOVERED_WRITE, p->prefix,
                      size, addr, value);
        break;
    default:
        g_assert_not_reached();
    }
}

/* End @key's suppressed group (policy above PRB_WARN_BURST) and window */
static void prb_warn_flush(PyqemuRegBlock *p, PrbWarnKey key)
{
    PrbWarnGroup *g = &p->warn[key];

    if (g->count >= 2) {
        prb_warn_log(p, key, g->size, g->addr, g->value);
    }
    if (g->count >= 3) {
        qemu_log_mask(LOG_GUEST_ERROR, PRB_FMT_SUPPRESSED, p->prefix,
                      g->count - 2, g->count, g->total);
    }
    g->count = 0;
    g->in_window = 0;
}

static void prb_warn_flush_all(PyqemuRegBlock *p)
{
    unsigned k;

    for (k = 0; k < PRB_WARN_NKEYS; k++) {
        prb_warn_flush(p, k);
    }
}

/* Exit notifier: QEMU exits (BQL held); end every open group. */
static void prb_warn_exit(Notifier *n, void *data)
{
    prb_warn_flush_all(container_of(n, PyqemuRegBlock, exit));
}

/*
 * The OC2 sink: log one message of the format string @key with the
 * arguments (prefix, @size, @addr, @value), under the policy above
 * PRB_WARN_BURST; @total is the per-device count of the format, this
 * message included.
 */
static void prb_warn(PyqemuRegBlock *p, PrbWarnKey key, uint64_t total,
                     unsigned size, hwaddr addr, uint64_t value)
{
    PrbWarnGroup *g = &p->warn[key];
    int64_t now;

    if (!qemu_loglevel_mask(LOG_GUEST_ERROR)) {
        return;
    }
    now = qemu_clock_get_ns(QEMU_CLOCK_REALTIME);
    if (g->in_window && (now < g->window_start ||
                         now - g->window_start >= PRB_WARN_WINDOW_NS)) {
        prb_warn_flush(p, key);
    }
    if (!g->in_window) {
        g->window_start = now;
    }
    if (g->in_window < PRB_WARN_BURST) {
        /* under the rate: the normal path */
        g->in_window++;
        prb_warn_log(p, key, size, addr, value);
        return;
    }
    if (!g->count) {
        /* the first message of a suppressed group */
        prb_warn_log(p, key, size, addr, value);
        qemu_log_mask(LOG_GUEST_ERROR, PRB_FMT_RATE_LIMITED, p->prefix,
                      PRB_WARN_BURST);
    }
    g->count++;
    g->size = size;
    g->addr = addr;
    g->value = value;
    g->total = total;
}

/*
 * D3: an access that hits no register is warned, never faulted: a read
 * returns 0 and a write is ignored.  The counters are the totals; the
 * OC2 sink only decides what is logged.
 */
static void prb_uncovered(PyqemuRegBlock *p, bool is_write, hwaddr addr,
                          unsigned size, uint64_t value)
{
    if (is_write) {
        p->uncovered_writes++;
        prb_warn(p, PRB_WARN_WRITE, p->uncovered_writes, size, addr,
                 value);
    } else {
        p->uncovered_reads++;
        prb_warn(p, PRB_WARN_READ, p->uncovered_reads, size, addr, 0);
    }
}

static uint64_t prb_read(void *opaque, hwaddr addr, unsigned size)
{
    PyqemuRegBlock *p = opaque;
    PyqemuReg *r = prb_find(p, addr, size);
    unsigned shift;
    uint64_t lane, v;

    if (!r) {
        prb_uncovered(p, false, addr, size, 0);
        return 0;
    }
    shift = prb_shift(p, r, addr, size);
    lane = MAKE_64BIT_MASK(shift, size * 8);
    /* clear-on-read clears the read lanes only (cor & re) */
    v = register_read(&r->info, lane, p->prefix, false);
    return (v & ~r->wo) >> shift;
}

static void prb_write(void *opaque, hwaddr addr, uint64_t value,
                      unsigned size)
{
    PyqemuRegBlock *p = opaque;
    PyqemuReg *r = prb_find(p, addr, size);
    unsigned shift;
    uint64_t lane;

    if (!r) {
        prb_uncovered(p, true, addr, size, value);
        return;
    }
    shift = prb_shift(p, r, addr, size);
    lane = MAKE_64BIT_MASK(shift, size * 8);
    register_write(&r->info, (value << shift) & lane, lane, p->prefix,
                   false);
}

static PyqemuRegBlock *prb_cast(DeviceState *dev, Error **errp)
{
    if (!object_dynamic_cast(OBJECT(dev), TYPE_PYQEMU_REGBLOCK)) {
        error_setg(errp, "%s is not a " TYPE_PYQEMU_REGBLOCK,
                   object_get_typename(OBJECT(dev)));
        return NULL;
    }
    return PYQEMU_REGBLOCK(dev);
}

typedef struct PrbKey {
    uint64_t offset;
    unsigned index;
} PrbKey;

static int prb_cmp(const void *a, const void *b)
{
    const PrbKey *x = a, *y = b;

    return x->offset < y->offset ? -1 : x->offset > y->offset;
}

static bool prb_spec_ok(const PyqemuRegBlockSpec *spec, Error **errp)
{
    unsigned i;

    if (!spec->name || !*spec->name || !spec->prefix || !*spec->prefix) {
        error_setg(errp, "the register block has no name or log prefix");
        return false;
    }
    /* UINT64_MAX means 2^64 to memory_region_init() */
    if (!spec->size || spec->size == UINT64_MAX) {
        error_setg(errp, "register block %s: size 0 or 2^64", spec->name);
        return false;
    }
    if (spec->endianness != DEVICE_BIG_ENDIAN &&
        spec->endianness != DEVICE_LITTLE_ENDIAN) {
        error_setg(errp, "register block %s: the endianness must be big "
                   "or little", spec->name);
        return false;
    }
    if (spec->nregs && !spec->regs) {
        error_setg(errp, "register block %s: no register array", spec->name);
        return false;
    }
    if (spec->nregs > INT32_MAX) {
        error_setg(errp, "register block %s: too many registers",
                   spec->name);
        return false;
    }
    for (i = 0; i < spec->nregs; i++) {
        const PyqemuRegSpec *s = &spec->regs[i];
        uint64_t wmask, nbytes;

        if (!s->name || !*s->name) {
            error_setg(errp, "register block %s: register %u has no name",
                       spec->name, i);
            return false;
        }
        if (s->width != 8 && s->width != 16 && s->width != 32 &&
            s->width != 64) {
            error_setg(errp, "register %s.%s: width %u is not 8, 16, 32 "
                       "or 64", spec->name, s->name, s->width);
            return false;
        }
        nbytes = s->width / 8;
        if (s->offset > spec->size || nbytes > spec->size - s->offset) {
            error_setg(errp, "register %s.%s: offset 0x%" PRIx64 " lies "
                       "outside the block (size 0x%" PRIx64 ")", spec->name,
                       s->name, s->offset, spec->size);
            return false;
        }
        wmask = MAKE_64BIT_MASK(0, s->width);
        if ((s->reset | s->ro | s->wo | s->w1c | s->cor) & ~wmask) {
            error_setg(errp, "register %s.%s: reset or masks wider than "
                       "%u bits", spec->name, s->name, s->width);
            return false;
        }
        if (s->flags & PYQEMU_REG_HOOKED) {
            error_setg(errp, "register %s.%s: per-register Python hooks are "
                       "not implemented (qemu:U266)", spec->name, s->name);
            return false;
        }
        if (s->flags) {
            error_setg(errp, "register %s.%s: unknown flags 0x%" PRIx32,
                       spec->name, s->name, s->flags);
            return false;
        }
    }
    return true;
}

static void prb_free(PyqemuRegBlock *p)
{
    unsigned i;

    for (i = 0; i < p->nregs; i++) {
        g_free(p->regs[i].name);
    }
    g_clear_pointer(&p->regs, g_free);
    g_clear_pointer(&p->order, g_free);
    g_clear_pointer(&p->data8, g_free);
    g_clear_pointer(&p->data16, g_free);
    g_clear_pointer(&p->data32, g_free);
    g_clear_pointer(&p->data64, g_free);
    g_clear_pointer(&p->name, g_free);
    g_clear_pointer(&p->prefix, g_free);
    p->nregs = 0;
    p->n8 = p->n16 = p->n32 = p->n64 = 0;
}

static void prb_fp_u64(GChecksum *c, uint64_t v)
{
    uint8_t b[8];

    stq_be_p(b, v);
    g_checksum_update(c, b, sizeof(b));
}

static void prb_fp_str(GChecksum *c, const char *s)
{
    size_t n = strlen(s);

    prb_fp_u64(c, n);
    g_checksum_update(c, (const guchar *)s, n);
}

/*
 * The migration identity of the descriptor (U261): SHA-256 over
 * PRB_FP_TAG, the block name and log prefix, the size, the endianness
 * and every register in offset order (@key, sorted) with its name,
 * offset, width, reset, ro, wo, w1c and cor masks and flags; integers as
 * 64-bit big-endian, strings length-prefixed, so the input is
 * unambiguous and the same on every host.  The names are in it because
 * a sysbus device's migration section is matched by realize order only
 * (the bus has no device path): two blocks of one layout but another
 * order are refused, not swapped.
 */
static void prb_fingerprint(PyqemuRegBlock *p, const PyqemuRegBlockSpec *spec,
                            const PrbKey *key)
{
    g_autoptr(GChecksum) c = g_checksum_new(G_CHECKSUM_SHA256);
    gsize len = sizeof(p->fp);
    unsigned i;

    prb_fp_str(c, PRB_FP_TAG);
    prb_fp_str(c, spec->name);
    prb_fp_str(c, spec->prefix);
    prb_fp_u64(c, spec->size);
    prb_fp_u64(c, p->big_endian);
    prb_fp_u64(c, spec->nregs);
    for (i = 0; i < spec->nregs; i++) {
        const PyqemuRegSpec *s = &spec->regs[key[i].index];

        prb_fp_str(c, s->name);
        prb_fp_u64(c, s->offset);
        prb_fp_u64(c, s->width);
        prb_fp_u64(c, s->reset);
        prb_fp_u64(c, s->ro);
        prb_fp_u64(c, s->wo);
        prb_fp_u64(c, s->w1c);
        prb_fp_u64(c, s->cor);
        prb_fp_u64(c, s->flags);
    }
    g_checksum_get_digest(c, p->fp, &len);
    assert(len == sizeof(p->fp));
}

bool pyqemu_regblock_configure(DeviceState *dev,
                               const PyqemuRegBlockSpec *spec,
                               Error **errp)
{
    PyqemuRegBlock *p;
    g_autofree PrbKey *key = NULL;
    unsigned i;

    assert(bql_locked());
    p = prb_cast(dev, errp);
    if (!p) {
        return false;
    }
    if (dev->realized || p->configured) {
        error_setg(errp, "the register block is realized or configured "
                   "already");
        return false;
    }
    if (!spec || !prb_spec_ok(spec, errp)) {
        return false;
    }
    key = g_new(PrbKey, spec->nregs ? spec->nregs : 1);
    for (i = 0; i < spec->nregs; i++) {
        key[i].offset = spec->regs[i].offset;
        key[i].index = i;
    }
    qsort(key, spec->nregs, sizeof(*key), prb_cmp);
    for (i = 1; i < spec->nregs; i++) {
        const PyqemuRegSpec *a = &spec->regs[key[i - 1].index];
        const PyqemuRegSpec *b = &spec->regs[key[i].index];

        if (b->offset < a->offset + a->width / 8) {
            error_setg(errp, "register %s.%s overlaps %s", spec->name,
                       b->name, a->name);
            return false;
        }
    }

    p->name = g_strdup(spec->name);
    p->prefix = g_strdup(spec->prefix);
    p->size = spec->size;
    p->big_endian = spec->endianness == DEVICE_BIG_ENDIAN;
    p->nregs = spec->nregs;
    p->regs = g_new0(PyqemuReg, spec->nregs);
    p->order = g_new0(unsigned, spec->nregs);
    for (i = 0; i < spec->nregs; i++) {
        switch (spec->regs[i].width) {
        case 8:
            p->n8++;
            break;
        case 16:
            p->n16++;
            break;
        case 32:
            p->n32++;
            break;
        default:
            p->n64++;
            break;
        }
    }
    p->data8 = g_new0(uint8_t, p->n8);
    p->data16 = g_new0(uint16_t, p->n16);
    p->data32 = g_new0(uint32_t, p->n32);
    p->data64 = g_new0(uint64_t, p->n64);

    {
        uint32_t k8 = 0, k16 = 0, k32 = 0, k64 = 0;

        for (i = 0; i < spec->nregs; i++) {
            const PyqemuRegSpec *s = &spec->regs[key[i].index];
            PyqemuReg *r = &p->regs[i];

            r->name = g_strdup(s->name);
            r->nbytes = s->width / 8;
            r->wo = s->wo;
            r->access.name = r->name;
            r->access.addr = s->offset;
            r->access.reset = s->reset;
            r->access.ro = s->ro;
            r->access.w1c = s->w1c;
            r->access.cor = s->cor;
            /* rsvd, unimp and the callbacks stay 0/NULL (U266) */
            switch (s->width) {
            case 8:
                r->info.data = &p->data8[k8++];
                break;
            case 16:
                r->info.data = &p->data16[k16++];
                break;
            case 32:
                r->info.data = &p->data32[k32++];
                break;
            default:
                r->info.data = &p->data64[k64++];
                break;
            }
            r->info.data_size = r->nbytes;
            r->info.access = &r->access;
            r->info.opaque = dev;
            p->order[key[i].index] = i;
        }
    }
    prb_fingerprint(p, spec, key);

    p->ops.read = prb_read;
    p->ops.write = prb_write;
    p->ops.endianness = spec->endianness;
    /* any access inside one register; the rest is uncovered (D3) */
    p->ops.valid.min_access_size = 1;
    p->ops.valid.max_access_size = 8;
    p->ops.valid.unaligned = true;
    p->ops.impl.min_access_size = 1;
    p->ops.impl.max_access_size = 8;
    p->ops.impl.unaligned = true;
    p->configured = true;
    return true;
}

bool pyqemu_regblock_stats(DeviceState *dev, uint64_t *uncovered_reads,
                           uint64_t *uncovered_writes, Error **errp)
{
    PyqemuRegBlock *p;

    assert(bql_locked());
    p = prb_cast(dev, errp);
    if (!p) {
        return false;
    }
    *uncovered_reads = p->uncovered_reads;
    *uncovered_writes = p->uncovered_writes;
    return true;
}

bool pyqemu_regblock_peek(DeviceState *dev, unsigned index,
                          uint64_t *value, Error **errp)
{
    PyqemuRegBlock *p;
    PyqemuReg *r;

    assert(bql_locked());
    p = prb_cast(dev, errp);
    if (!p) {
        return false;
    }
    if (!p->configured || index >= p->nregs) {
        error_setg(errp, "the register block has no register %u", index);
        return false;
    }
    r = &p->regs[p->order[index]];
    switch (r->nbytes) {
    case 1:
        *value = *(uint8_t *)r->info.data;
        break;
    case 2:
        *value = *(uint16_t *)r->info.data;
        break;
    case 4:
        *value = *(uint32_t *)r->info.data;
        break;
    default:
        *value = *(uint64_t *)r->info.data;
        break;
    }
    return true;
}

static void prb_reset_regs(PyqemuRegBlock *p)
{
    unsigned i;

    for (i = 0; i < p->nregs; i++) {
        register_reset(&p->regs[i].info);
    }
}

static void prb_realize(DeviceState *dev, Error **errp)
{
    PyqemuRegBlock *p = PYQEMU_REGBLOCK(dev);

    assert(bql_locked());
    if (!p->configured) {
        error_setg(errp, "the " TYPE_PYQEMU_REGBLOCK " has no descriptor "
                   "(use Machine.add_register_block())");
        return;
    }
    if (p->regions_init) {
        error_setg(errp, "the " TYPE_PYQEMU_REGBLOCK " region is "
                   "initialized already; it is not realized again");
        return;
    }
    memory_region_init_io(&p->mr, OBJECT(dev), &p->ops, p, p->name,
                          p->size);
    sysbus_init_mmio(SYS_BUS_DEVICE(dev), &p->mr);
    p->regions_init = true;
    /* the storage holds the reset values from realize on */
    prb_reset_regs(p);
    /* removed by unrealize, or by finalize if unrealize never ran */
    p->exit.notify = prb_warn_exit;
    qemu_add_exit_notifier(&p->exit);
    p->exit_added = true;
}

static void prb_warn_exit_remove(PyqemuRegBlock *p)
{
    if (p->exit_added) {
        qemu_remove_exit_notifier(&p->exit);
        p->exit_added = false;
    }
}

static void prb_unrealize(DeviceState *dev)
{
    PyqemuRegBlock *p = PYQEMU_REGBLOCK(dev);

    /* the end of every suppressed group (OC2); no exit callback after */
    prb_warn_flush_all(p);
    prb_warn_exit_remove(p);
    /* the wrapper unmaps first; this is the defensive, idempotent net */
    if (p->regions_init && p->mr.container) {
        memory_region_del_subregion(p->mr.container, &p->mr);
        SYS_BUS_DEVICE(dev)->mmio[0].addr = -1;
    }
}

static void prb_reset_hold(Object *obj, ResetType type)
{
    PyqemuRegBlockClass *pc = PYQEMU_REGBLOCK_GET_CLASS(obj);
    PyqemuRegBlock *p = PYQEMU_REGBLOCK(obj);

    if (pc->parent_phases.hold) {
        pc->parent_phases.hold(obj, type);
    }
    /* reset ends every suppressed group and restarts its window (OC2) */
    prb_warn_flush_all(p);
    prb_reset_regs(p);
}

static void prb_finalize(Object *obj)
{
    PyqemuRegBlock *p = PYQEMU_REGBLOCK(obj);

    /* a group that unrealize ended logs nothing here */
    prb_warn_flush_all(p);
    prb_warn_exit_remove(p);
    /* the region, a QOM child, was finalized before */
    prb_free(p);
}

/*
 * The descriptor check (U261): the fingerprint is the first field, so a
 * destination of another descriptor fails the load here, before the
 * register arrays (whose counts it does not send) are read.
 */
static bool prb_fp_load(QEMUFile *f, void *pv, size_t size,
                        const VMStateField *field, Error **errp)
{
    PyqemuRegBlock *p = container_of(pv, PyqemuRegBlock, fp);
    uint8_t in[PRB_FP_LEN];

    assert(size == sizeof(in));
    if (qemu_get_buffer(f, in, sizeof(in)) != sizeof(in)) {
        error_setg(errp, TYPE_PYQEMU_REGBLOCK " %s: the register state "
                   "is truncated", p->prefix);
        return false;
    }
    if (memcmp(in, p->fp, sizeof(in))) {
        error_setg(errp, TYPE_PYQEMU_REGBLOCK " %s (block %s): the "
                   "incoming register state is of another descriptor "
                   "(fingerprint %016" PRIx64 "..., here %016" PRIx64
                   "...); not loaded", p->prefix, p->name, ldq_be_p(in),
                   ldq_be_p(p->fp));
        return false;
    }
    return true;
}

static bool prb_fp_save(QEMUFile *f, void *pv, size_t size,
                        const VMStateField *field, JSONWriter *vmdesc,
                        Error **errp)
{
    qemu_put_buffer(f, pv, size);
    return true;
}

static const VMStateInfo prb_fp_info = {
    .name = "pyqemu-regblock-descriptor",
    .load = prb_fp_load,
    .save = prb_fp_save,
};

/*
 * OC7-A (U261): the register state.  The arrays are not VMS_ALLOC: the
 * destination's own, of the same counts (the fingerprint checked them),
 * are filled in place, so every RegisterInfo.data stays valid.
 */
static const VMStateDescription prb_vmstate = {
    .name = TYPE_PYQEMU_REGBLOCK,
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_BUFFER_UNSAFE_INFO(fp, PyqemuRegBlock, 0, prb_fp_info,
                                   PRB_FP_LEN),
        VMSTATE_VARRAY_UINT32(data8, PyqemuRegBlock, n8, 0,
                              vmstate_info_uint8, uint8_t),
        VMSTATE_VARRAY_UINT32(data16, PyqemuRegBlock, n16, 0,
                              vmstate_info_uint16, uint16_t),
        VMSTATE_VARRAY_UINT32(data32, PyqemuRegBlock, n32, 0,
                              vmstate_info_uint32, uint32_t),
        VMSTATE_VARRAY_UINT32(data64, PyqemuRegBlock, n64, 0,
                              vmstate_info_uint64, uint64_t),
        VMSTATE_END_OF_LIST()
    },
};

static void prb_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    ResettableClass *rc = RESETTABLE_CLASS(oc);
    PyqemuRegBlockClass *pc = PYQEMU_REGBLOCK_CLASS(oc);

    dc->desc = "Generic SVD-backed register block (pyqemu)";
    dc->realize = prb_realize;
    dc->unrealize = prb_unrealize;
    dc->vmsd = &prb_vmstate;
    dc->hotpluggable = false;
    /* configured through Machine.add_register_block only */
    dc->user_creatable = false;
    resettable_class_set_parent_phases(rc, NULL, prb_reset_hold, NULL,
                                       &pc->parent_phases);
}

static const TypeInfo prb_info = {
    .name = TYPE_PYQEMU_REGBLOCK,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(PyqemuRegBlock),
    .instance_finalize = prb_finalize,
    .class_size = sizeof(PyqemuRegBlockClass),
    .class_init = prb_class_init,
};

static void prb_register_types(void)
{
    type_register_static(&prb_info);
}

type_init(prb_register_types)
