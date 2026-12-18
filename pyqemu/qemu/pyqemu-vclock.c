/*
 * The pyqemu-vclock object: lockstep grant boundaries on the virtual
 * clock (U216, the U47 prerequisite)
 *
 * The contract is .agents/knowledge/patterns/virtual-clock-hook.md,
 * sections 3 and 7 (state machine, locks, failure, teardown).
 *
 * States: RUNNING (vCPUs may run up to the horizon), PARKING (the
 * boundary fired at the horizon; the park bottom half is due), WAITING
 * (vCPUs paused, QEMU_CLOCK_VIRTUAL disabled and standing at the park
 * instant), FAILED (an invariant, overflow or queue fault; vCPUs kept
 * paused) and DETACHED.
 *
 * Threads and locks:
 * - The boundary callback runs with the BQL, on the vCPU thread under
 *   icount (or on the main thread).  It only writes fields, stops and
 *   kicks the vCPUs and schedules a bottom half: never
 *   pause_all_vcpus() or qemu_clock_enable() there (the clock's own
 *   timer callback would deadlock).
 * - The apply and park bottom halves run on the main loop with the
 *   BQL; only they (and attach/detach) change the state, the horizon
 *   and the core guard.
 * - post_grant(), snapshot(), now(), wake_fd(), wake_clear() and the
 *   test hooks run on any thread without the BQL.
 * - Lock order: BQL, then snap_lock or pending_lock; the two are never
 *   nested and never held across a QEMU call (snapshot() reads the
 *   core guard, an atomic load, under snap_lock).  Every field of the
 *   object that snapshot() returns is written under snap_lock (and
 *   the BQL), so those fields form one consistent copy.  guard_ns is
 *   the exception: the core guard is written with qatomic_set() under
 *   the BQL only, after or before the section that changes the
 *   horizon, so a snapshot may pair a new horizon with the previous
 *   guard for the length of one bottom half; it is diagnostic.
 *
 * No static mutable state: everything is in the object; the only
 * process-global state touched is QEMU's virtual clock and its
 * time_horizon_ns guard, one per process like the machine (D1).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/main-loop.h"
#include "qemu/event_notifier.h"
#include "qemu/host-utils.h"
#include "qemu/thread.h"
#include "qemu/timer.h"
#include "qom/object.h"
#include "hw/core/boards.h"
#include "hw/core/cpu.h"
#include "hw/core/qdev.h"
#include "exec/icount.h"
#include "system/cpus.h"
#include "system/replay.h"
#include "system/runstate.h"
#include "pyqemu-vclock.h"

OBJECT_DECLARE_SIMPLE_TYPE(PyqemuVclock, PYQEMU_VCLOCK)

struct PyqemuVclock {
    Object parent_obj;

    /* Leaf locks; see the file comment. */
    QemuMutex snap_lock;
    QemuMutex pending_lock;

    /* BQL + snap_lock (the snapshot) */
    PyqemuVclockState state;
    int shift;
    int64_t claim_vtime_ns;
    int64_t claim_icount;
    int64_t horizon_ns;         /* in [0, INT64_MAX - 1] while attached */
    uint64_t ledger_ns;
    uint64_t grants;
    int64_t wait_vtime_ns;
    int64_t wait_icount;
    uint64_t wait_grants;
    uint64_t waits;
    uint64_t parks;
    uint64_t fail_holds;
    uint64_t probe_fires;
    int64_t probe_vtime_ns;
    int64_t probe_icount;
    char fail_reason[PYQEMU_VCLOCK_REASON_MAX];

    /* pending_lock: the posted, unapplied grants */
    uint64_t pending[PYQEMU_VCLOCK_QUEUE];
    unsigned pending_head;
    unsigned pending_count;
    bool closed;
    bool overflowed;            /* sticky */

    /* BQL */
    QEMUTimer *boundary;        /* QEMU_CLOCK_VIRTUAL, at the horizon */
    QEMUTimer *probe;           /* test-only, created on first use */
    QEMUBH *apply_bh;
    QEMUBH *park_bh;
    QEMUBH *test_bh;
    EventNotifier wake;
    bool wake_ok;

    /* atomics (test hooks) */
    bool test_hold_park;
    unsigned test_pending;
};

/* --- Helpers (BQL) --- */

static int64_t vclock_vtime(void)
{
    return qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
}

static void vclock_set_state(PyqemuVclock *vc, PyqemuVclockState state)
{
    assert(bql_locked());
    qemu_mutex_lock(&vc->snap_lock);
    vc->state = state;
    qemu_mutex_unlock(&vc->snap_lock);
}

static bool vclock_all_stopped(void)
{
    CPUState *cpu;

    CPU_FOREACH(cpu) {
        if (!cpu->stopped) {
            return false;
        }
    }
    return true;
}

/*
 * Ask every vCPU to stop, without waiting: what cpu_pause() does for
 * another thread, and an exit of the current vCPU if this is its
 * thread.  pause_all_vcpus() in a bottom half waits for them.
 */
static void vclock_stop_vcpus(void)
{
    CPUState *cpu;

    CPU_FOREACH(cpu) {
        cpu->stop = true;
        qemu_cpu_kick(cpu);
    }
    if (current_cpu) {
        cpu_exit(current_cpu);
    }
}

/*
 * In FAILED: pause the vCPUs (the clock is then disabled, and the core
 * guard keeps it so) and re-arm the boundary at the horizon, so that a
 * foreign resume fires it and the callback holds the vCPUs again
 * instead of leaving them at a zero budget with no boundary.
 */
static void vclock_fail_hold(PyqemuVclock *vc)
{
    assert(bql_locked());
    pause_all_vcpus();
    if (vc->state != PYQEMU_VCLOCK_FAILED || !vc->boundary) {
        return;
    }
    timer_mod_ns(vc->boundary, vc->horizon_ns);
    qemu_mutex_lock(&vc->snap_lock);
    vc->fail_holds++;
    qemu_mutex_unlock(&vc->snap_lock);
}

static void G_GNUC_PRINTF(2, 3) vclock_fail(PyqemuVclock *vc,
                                            const char *fmt, ...)
{
    va_list ap;

    assert(bql_locked());
    if (vc->state == PYQEMU_VCLOCK_DETACHED ||
        vc->state == PYQEMU_VCLOCK_FAILED) {
        return;
    }
    /*
     * FAILED first: pause_all_vcpus() drops the BQL, and a boundary
     * that fires meanwhile must only hold the vCPUs.  The guard stays
     * at the last horizon, so nothing runs past the ledger.  The
     * boundary is re-armed by the hold, also after a failure in
     * PARKING or in park_bh, where it had fired already.
     */
    qemu_mutex_lock(&vc->snap_lock);
    vc->state = PYQEMU_VCLOCK_FAILED;
    va_start(ap, fmt);
    vsnprintf(vc->fail_reason, sizeof(vc->fail_reason), fmt, ap);
    va_end(ap);
    qemu_mutex_unlock(&vc->snap_lock);
    vclock_fail_hold(vc);
    event_notifier_set(&vc->wake);
}

/* --- Boundary timer and bottom halves --- */

static void vclock_boundary_cb(void *opaque)
{
    PyqemuVclock *vc = opaque;
    int64_t now = vclock_vtime();

    assert(bql_locked());
    switch (vc->state) {
    case PYQEMU_VCLOCK_RUNNING:
        if (now < vc->horizon_ns) {
            /* a grant raised the horizon after the timer was due */
            timer_mod_ns(vc->boundary, vc->horizon_ns);
            return;
        }
        break;
    case PYQEMU_VCLOCK_WAITING:
        if (vclock_all_stopped()) {
            /*
             * Something outside the object re-enabled the clock while
             * parked (gdbstub single-step, unsupported): no re-arm,
             * it would fire again at once (the accepted gap of
             * virtual-clock-hook.md section 3.3).
             */
            return;
        }
        /* a foreign resume (reset, wakeup, cont): park again */
        break;
    case PYQEMU_VCLOCK_FAILED:
        /*
         * A foreign resume after a failure: stop the vCPUs; park_bh
         * pauses them and re-arms the boundary (not here: at the
         * current instant it would fire again at once).
         */
        vclock_stop_vcpus();
        qemu_bh_schedule(vc->park_bh);
        return;
    case PYQEMU_VCLOCK_PARKING:
    case PYQEMU_VCLOCK_DETACHED:
    default:
        return;
    }

    vclock_stop_vcpus();
    vclock_set_state(vc, PYQEMU_VCLOCK_PARKING);
    if (!qatomic_read(&vc->test_hold_park)) {
        qemu_bh_schedule(vc->park_bh);
    }
}

static void vclock_park_bh(void *opaque)
{
    PyqemuVclock *vc = opaque;
    int64_t now, icount, unit;

    if (vc->state == PYQEMU_VCLOCK_FAILED) {
        vclock_fail_hold(vc);
        return;
    }
    if (vc->state != PYQEMU_VCLOCK_PARKING) {
        return;
    }
    pause_all_vcpus();
    if (vc->state != PYQEMU_VCLOCK_PARKING) {
        return;
    }
    now = vclock_vtime();
    if (now < vc->horizon_ns) {
        /*
         * A grant came in during PARKING: apply_bh stored the horizon
         * and re-armed the boundary; raise the guard only now, with
         * every vCPU paused, and run on without a WAITING.
         */
        icount_set_time_horizon(vc->horizon_ns);
        vclock_set_state(vc, PYQEMU_VCLOCK_RUNNING);
        resume_all_vcpus();
        return;
    }

    /* the ceiling rounding of the last budget (Q7) */
    unit = INT64_C(1) << vc->shift;
    if (now - vc->horizon_ns >= unit) {
        vclock_fail(vc, "parked at %" PRId64 " ns, %" PRId64 " ns past the "
                    "horizon %" PRId64 " ns (allowed: less than %" PRId64
                    ")", now, now - vc->horizon_ns, vc->horizon_ns, unit);
        return;
    }

    /*
     * Re-arm at the horizon.  The clock is disabled and the core guard
     * keeps it so, so the timer only fires on a foreign resume.
     */
    timer_mod_ns(vc->boundary, vc->horizon_ns);
    icount = icount_get_raw();

    qemu_mutex_lock(&vc->snap_lock);
    vc->parks++;
    if (vc->waits == 0 || now != vc->wait_vtime_ns ||
        vc->grants != vc->wait_grants) {
        vc->wait_vtime_ns = now;
        vc->wait_icount = icount;
        vc->wait_grants = vc->grants;
        vc->waits++;
    }
    vc->state = PYQEMU_VCLOCK_WAITING;
    qemu_mutex_unlock(&vc->snap_lock);
    event_notifier_set(&vc->wake);
}

static void vclock_apply_bh(void *opaque)
{
    PyqemuVclock *vc = opaque;
    uint64_t grants[PYQEMU_VCLOCK_QUEUE];
    unsigned i, n;
    bool overflowed, resume;
    int64_t horizon;
    uint64_t added = 0;

    qemu_mutex_lock(&vc->pending_lock);
    n = vc->pending_count;
    for (i = 0; i < n; i++) {
        grants[i] = vc->pending[(vc->pending_head + i) % PYQEMU_VCLOCK_QUEUE];
    }
    vc->pending_head = 0;
    vc->pending_count = 0;
    overflowed = vc->overflowed;
    qemu_mutex_unlock(&vc->pending_lock);

    if (vc->state == PYQEMU_VCLOCK_DETACHED ||
        vc->state == PYQEMU_VCLOCK_FAILED) {
        return;
    }
    if (overflowed) {
        vclock_fail(vc, "more than %d grants were posted and not applied",
                    PYQEMU_VCLOCK_QUEUE);
        return;
    }
    if (n == 0) {
        return;
    }

    /* unsigned arithmetic; horizon_ns stays in [0, INT64_MAX - 1] */
    horizon = vc->horizon_ns;
    for (i = 0; i < n; i++) {
        if (grants[i] == 0) {
            vclock_fail(vc, "a grant of 0 ns");
            return;
        }
        if (grants[i] > (uint64_t)(INT64_MAX - 1) - (uint64_t)horizon) {
            vclock_fail(vc, "a grant of %" PRIu64 " ns overflows the "
                        "horizon %" PRId64 " ns", grants[i], horizon);
            return;
        }
        horizon += (int64_t)grants[i];
        added += grants[i];
    }

    /*
     * One snapshot section for the ledger and the state: a reader never
     * sees WAITING with grants that the park did not account for.
     */
    resume = vc->state == PYQEMU_VCLOCK_WAITING;
    qemu_mutex_lock(&vc->snap_lock);
    vc->horizon_ns = horizon;
    vc->ledger_ns += added;
    vc->grants += n;
    if (resume) {
        vc->state = PYQEMU_VCLOCK_RUNNING;
    }
    qemu_mutex_unlock(&vc->snap_lock);

    timer_mod_ns(vc->boundary, horizon);
    if (vc->state == PYQEMU_VCLOCK_PARKING) {
        /*
         * The vCPUs are stopping and count as idle: a raised guard
         * would let the warp move toward the new horizon before the
         * park.  park_bh raises it before it resumes.
         */
        return;
    }
    assert(vc->state == PYQEMU_VCLOCK_RUNNING);
    icount_set_time_horizon(horizon);
    if (resume) {
        /* the guard and the boundary first, then the vCPUs */
        resume_all_vcpus();
        event_notifier_set(&vc->wake);
    }
}

static void vclock_probe_cb(void *opaque)
{
    PyqemuVclock *vc = opaque;
    int64_t now = vclock_vtime();
    int64_t icount = icount_get_raw();

    qemu_mutex_lock(&vc->snap_lock);
    vc->probe_fires++;
    vc->probe_vtime_ns = now;
    vc->probe_icount = icount;
    qemu_mutex_unlock(&vc->snap_lock);
}

static void vclock_test_bh(void *opaque)
{
    PyqemuVclock *vc = opaque;
    unsigned what = qatomic_xchg(&vc->test_pending, 0);

    if (vc->state == PYQEMU_VCLOCK_DETACHED) {
        return;
    }
    if (what & PYQEMU_VCLOCK_TEST_PROBE) {
        if (!vc->probe) {
            vc->probe = timer_new_ns(QEMU_CLOCK_VIRTUAL, vclock_probe_cb, vc);
        }
        timer_mod_ns(vc->probe, vclock_vtime());
    }
    if (what & PYQEMU_VCLOCK_TEST_RESET) {
        qemu_system_reset_request(SHUTDOWN_CAUSE_HOST_QMP_SYSTEM_RESET);
    }
    if (what & PYQEMU_VCLOCK_TEST_RESUME) {
        resume_all_vcpus();
    }
    if (what & PYQEMU_VCLOCK_TEST_KICK) {
        qemu_clock_notify(QEMU_CLOCK_VIRTUAL);
    }
    if (what & PYQEMU_VCLOCK_TEST_PAUSE) {
        pause_all_vcpus();
    }
}

/* --- Entry points --- */

PyqemuVclock *pyqemu_vclock_attach(MachineState *ms, Error **errp)
{
    PyqemuVclock *vc;
    int64_t now, unit;
    int ret;

    if (!bql_locked()) {
        error_setg(errp, "pyqemu-vclock: attach needs the BQL");
        return NULL;
    }
    if (!ms || !phase_check(PHASE_MACHINE_READY)) {
        error_setg(errp, "pyqemu-vclock: attach needs a ready machine");
        return NULL;
    }
    if (object_resolve_path_component(OBJECT(ms), PYQEMU_VCLOCK_CHILD) ||
        icount_get_time_horizon() != INT64_MAX) {
        error_setg(errp, "pyqemu-vclock: the machine already has a "
                   "virtual-clock hook (one per process, never again "
                   "after a detach)");
        return NULL;
    }
    if (!runstate_check(RUN_STATE_PRELAUNCH)) {
        error_setg(errp, "pyqemu-vclock: attach before the VM starts "
                   "(run state prelaunch), not in run state %s",
                   RunState_str(runstate_get()));
        return NULL;
    }
    if (icount_enabled() != ICOUNT_PRECISE) {
        error_setg(errp, "pyqemu-vclock: lockstep needs icount with a "
                   "fixed shift: -icount shift=N,sleep=off");
        return NULL;
    }
    /* sleep=off also excludes align=on, which QEMU refuses with it */
    if (icount_sleep_enabled()) {
        error_setg(errp, "pyqemu-vclock: lockstep needs -icount sleep=off");
        return NULL;
    }
    if (replay_mode != REPLAY_MODE_NONE) {
        error_setg(errp, "pyqemu-vclock: lockstep does not support "
                   "record/replay");
        return NULL;
    }
    unit = icount_to_ns(1);
    now = vclock_vtime();
    if (unit <= 0 || (unit & (unit - 1)) || now < 0 || now >= INT64_MAX) {
        error_setg(errp, "pyqemu-vclock: unexpected icount state "
                   "(%" PRId64 " ns per instruction, now %" PRId64 ")",
                   unit, now);
        return NULL;
    }

    vc = PYQEMU_VCLOCK(object_new(TYPE_PYQEMU_VCLOCK));
    ret = event_notifier_init(&vc->wake, false);
    if (ret < 0) {
        error_setg_errno(errp, -ret, "pyqemu-vclock: event notifier");
        object_unref(OBJECT(vc));
        return NULL;
    }
    vc->wake_ok = true;
    vc->apply_bh = qemu_bh_new(vclock_apply_bh, vc);
    vc->park_bh = qemu_bh_new(vclock_park_bh, vc);
    vc->test_bh = qemu_bh_new(vclock_test_bh, vc);
    vc->boundary = timer_new_ns(QEMU_CLOCK_VIRTUAL, vclock_boundary_cb, vc);

    qemu_mutex_lock(&vc->snap_lock);
    vc->shift = ctz64(unit);
    vc->claim_vtime_ns = now;
    vc->claim_icount = icount_get_raw();
    vc->horizon_ns = now;
    vc->state = PYQEMU_VCLOCK_RUNNING;
    qemu_mutex_unlock(&vc->snap_lock);

    object_property_add_child(OBJECT(ms), PYQEMU_VCLOCK_CHILD, OBJECT(vc));
    object_unref(OBJECT(vc));

    /*
     * The guard first: the timer_mod() below kicks the round-robin
     * thread, which must not re-enable the clock for a vCPU that
     * cannot run.  The boundary is due at once: the first resume
     * parks before any instruction runs (Q9).
     */
    icount_set_time_horizon(now);
    timer_mod_ns(vc->boundary, now);
    return vc;
}

bool pyqemu_vclock_post_grant(PyqemuVclock *vc, uint64_t advance_ns,
                              Error **errp)
{
    bool closed, full = false;

    qemu_mutex_lock(&vc->pending_lock);
    closed = vc->closed;
    if (!closed) {
        if (vc->pending_count == PYQEMU_VCLOCK_QUEUE) {
            vc->overflowed = true;
            full = true;
        } else {
            vc->pending[(vc->pending_head + vc->pending_count) %
                        PYQEMU_VCLOCK_QUEUE] = advance_ns;
            vc->pending_count++;
        }
    }
    qemu_mutex_unlock(&vc->pending_lock);

    if (closed) {
        error_setg(errp, "pyqemu-vclock: detached");
        return false;
    }
    /* wait-free and thread-safe; the main loop applies (or fails) */
    qemu_bh_schedule(vc->apply_bh);
    if (full) {
        error_setg(errp, "pyqemu-vclock: %d grants are pending; the "
                   "lockstep run fails", PYQEMU_VCLOCK_QUEUE);
        return false;
    }
    return true;
}

void pyqemu_vclock_snapshot(PyqemuVclock *vc, PyqemuVclockStatus *out)
{
    qemu_mutex_lock(&vc->snap_lock);
    out->state = vc->state;
    out->shift = vc->shift;
    out->claim_vtime_ns = vc->claim_vtime_ns;
    out->claim_icount = vc->claim_icount;
    out->horizon_ns = vc->horizon_ns;
    out->ledger_ns = vc->ledger_ns;
    out->grants = vc->grants;
    out->wait_vtime_ns = vc->wait_vtime_ns;
    out->wait_icount = vc->wait_icount;
    out->wait_grants = vc->wait_grants;
    out->waits = vc->waits;
    out->parks = vc->parks;
    out->fail_holds = vc->fail_holds;
    out->probe_fires = vc->probe_fires;
    out->probe_vtime_ns = vc->probe_vtime_ns;
    out->probe_icount = vc->probe_icount;
    memcpy(out->fail_reason, vc->fail_reason, sizeof(out->fail_reason));
    out->guard_ns = icount_get_time_horizon();
    qemu_mutex_unlock(&vc->snap_lock);
}

int64_t pyqemu_vclock_now(PyqemuVclock *vc)
{
    return vclock_vtime();
}

int pyqemu_vclock_wake_fd(PyqemuVclock *vc)
{
    return event_notifier_get_fd(&vc->wake);
}

bool pyqemu_vclock_wake_clear(PyqemuVclock *vc)
{
    return event_notifier_test_and_clear(&vc->wake);
}

void pyqemu_vclock_detach(PyqemuVclock *vc)
{
    assert(bql_locked());

    qemu_mutex_lock(&vc->pending_lock);
    vc->closed = true;
    vc->pending_head = 0;
    vc->pending_count = 0;
    qemu_mutex_unlock(&vc->pending_lock);

    if (vc->state == PYQEMU_VCLOCK_DETACHED) {
        return;
    }
    vclock_set_state(vc, PYQEMU_VCLOCK_DETACHED);
    icount_set_time_horizon(INT64_MAX);
    /* the timer callbacks run with the BQL too: they cannot be running */
    g_clear_pointer(&vc->boundary, timer_free);
    g_clear_pointer(&vc->probe, timer_free);
    event_notifier_set(&vc->wake);
}

void pyqemu_vclock_test_hold_park(PyqemuVclock *vc, bool hold)
{
    qatomic_set(&vc->test_hold_park, hold);
    if (!hold) {
        /* park_bh only acts in PARKING */
        qemu_bh_schedule(vc->park_bh);
    }
}

bool pyqemu_vclock_test_inject(PyqemuVclock *vc, unsigned what,
                               Error **errp)
{
    bool closed;

    if (what & ~(PYQEMU_VCLOCK_TEST_RESUME | PYQEMU_VCLOCK_TEST_RESET |
                 PYQEMU_VCLOCK_TEST_PROBE | PYQEMU_VCLOCK_TEST_KICK |
                 PYQEMU_VCLOCK_TEST_PAUSE)) {
        error_setg(errp, "pyqemu-vclock: unknown test injection 0x%x", what);
        return false;
    }
    qemu_mutex_lock(&vc->pending_lock);
    closed = vc->closed;
    qemu_mutex_unlock(&vc->pending_lock);
    if (closed) {
        error_setg(errp, "pyqemu-vclock: detached");
        return false;
    }
    qatomic_or(&vc->test_pending, what);
    qemu_bh_schedule(vc->test_bh);
    return true;
}

/* --- QOM type --- */

static void vclock_instance_init(Object *obj)
{
    PyqemuVclock *vc = PYQEMU_VCLOCK(obj);

    qemu_mutex_init(&vc->snap_lock);
    qemu_mutex_init(&vc->pending_lock);
    vc->state = PYQEMU_VCLOCK_DETACHED;
    vc->wait_vtime_ns = -1;
    vc->wait_icount = -1;
    vc->probe_vtime_ns = -1;
    vc->probe_icount = -1;
}

static void vclock_instance_finalize(Object *obj)
{
    PyqemuVclock *vc = PYQEMU_VCLOCK(obj);

    /*
     * Only after the last reference: the machine's child property
     * (removed only by an unparent) and the Python handles, which are
     * dropped with the BQL held.
     */
    if (vc->state != PYQEMU_VCLOCK_DETACHED) {
        pyqemu_vclock_detach(vc);
    }
    g_clear_pointer(&vc->boundary, timer_free);
    g_clear_pointer(&vc->probe, timer_free);
    g_clear_pointer(&vc->apply_bh, qemu_bh_delete);
    g_clear_pointer(&vc->park_bh, qemu_bh_delete);
    g_clear_pointer(&vc->test_bh, qemu_bh_delete);
    if (vc->wake_ok) {
        event_notifier_cleanup(&vc->wake);
        vc->wake_ok = false;
    }
    qemu_mutex_destroy(&vc->pending_lock);
    qemu_mutex_destroy(&vc->snap_lock);
}

static const TypeInfo pyqemu_vclock_info = {
    .name = TYPE_PYQEMU_VCLOCK,
    .parent = TYPE_OBJECT,
    .instance_size = sizeof(PyqemuVclock),
    .instance_init = vclock_instance_init,
    .instance_finalize = vclock_instance_finalize,
};

static void pyqemu_vclock_register_types(void)
{
    type_register_static(&pyqemu_vclock_info);
}

type_init(pyqemu_vclock_register_types)
