/*
 * The pyqemu-vclock object: lockstep grant boundaries on the virtual
 * clock (U216, the U47 prerequisite)
 *
 * Fork-only, private to the Python extensions: the type lives in the
 * shared core libpyqemu-core.so beside pyqemu-board.  One object per
 * machine, the QOM child /machine/pyqemu-vclock.  It holds an absolute
 * horizon, the virtual time at attach plus every applied grant, and
 * keeps QEMU_CLOCK_VIRTUAL from passing it: a boundary timer parks the
 * vCPUs at the horizon (pause_all_vcpus() from a bottom half, the run
 * state stays running) and the core guard (icount_set_time_horizon())
 * bounds the icount budget and the idle warp and keeps the clock
 * disabled while parked.  A grant raises the horizon and resumes.
 * See pyqemu-vclock.c and .agents/knowledge/patterns/virtual-clock-hook.md.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef PYQEMU_VCLOCK_H
#define PYQEMU_VCLOCK_H

#include "qapi/error.h"

#define TYPE_PYQEMU_VCLOCK "pyqemu-vclock"

/* The fixed QOM child name on the machine. */
#define PYQEMU_VCLOCK_CHILD "pyqemu-vclock"

/* Posted grants not applied yet; one more is a protocol fault. */
#define PYQEMU_VCLOCK_QUEUE 64

#define PYQEMU_VCLOCK_REASON_MAX 160

typedef struct PyqemuVclock PyqemuVclock;

typedef enum PyqemuVclockState {
    PYQEMU_VCLOCK_DETACHED,
    PYQEMU_VCLOCK_RUNNING,
    PYQEMU_VCLOCK_PARKING,
    PYQEMU_VCLOCK_WAITING,
    PYQEMU_VCLOCK_FAILED,
} PyqemuVclockState;

/*
 * A consistent copy of the object's state, taken under its snapshot
 * lock.  Times are QEMU_CLOCK_VIRTUAL ns; icounts are raw instruction
 * counts (icount_get_raw()).
 */
typedef struct PyqemuVclockStatus {
    int state;                  /* PyqemuVclockState */
    int shift;                  /* icount shift: 2^shift ns per insn */
    int64_t claim_vtime_ns;     /* virtual time at attach */
    int64_t claim_icount;
    int64_t horizon_ns;         /* claim_vtime_ns + ledger_ns */
    uint64_t ledger_ns;         /* sum of the applied grants */
    uint64_t grants;            /* number of applied grants */
    /* the last distinct completed park; -1 and 0 before the first */
    int64_t wait_vtime_ns;
    int64_t wait_icount;
    uint64_t wait_grants;
    uint64_t waits;             /* distinct parks: one WAITING each */
    uint64_t parks;             /* every completed park */
    uint64_t fail_holds;        /* FAILED: vCPUs paused, boundary re-armed */
    int64_t guard_ns;           /* the core guard, INT64_MAX if unset */
    /* the test probe timer (pyqemu_vclock_test_inject) */
    uint64_t probe_fires;
    int64_t probe_vtime_ns;
    int64_t probe_icount;
    char fail_reason[PYQEMU_VCLOCK_REASON_MAX];
} PyqemuVclockStatus;

/*
 * Attach a pyqemu-vclock to @ms: main thread, BQL held, machine ready
 * and the VM not started yet (run state prelaunch).  Requires icount
 * with a fixed shift (precise mode), sleep=off and no record/replay.
 * Refused while @ms already has a pyqemu-vclock child (also after a
 * detach: the child stays) or while the process's core guard is set
 * (another attached hook).  After a detach the guard is clear, so a
 * different machine of the same process could attach; one machine
 * per process (D1) makes that moot, and nothing else enforces one
 * hook per process.  The horizon starts at the current virtual
 * time, so the first resume parks before any instruction runs.
 * Returns the object, borrowed: the machine owns it as a QOM child;
 * a caller that keeps it takes its own reference.  NULL with @errp
 * set on failure.
 */
PyqemuVclock *pyqemu_vclock_attach(MachineState *ms, Error **errp);

/*
 * Post a grant of @advance_ns: any thread, without the BQL (and
 * without the GIL in the extension).  The main loop applies the queued
 * grants in arrival order.  False with @errp set after a detach or
 * when PYQEMU_VCLOCK_QUEUE grants are pending, which also fails the
 * object (a protocol fault).  A grant of 0 or one that overflows the
 * horizon fails the object when it is applied.  The caller keeps @vc
 * referenced for the duration of the call.
 */
bool pyqemu_vclock_post_grant(PyqemuVclock *vc, uint64_t advance_ns,
                              Error **errp);

/* Copy the state into @out: any thread, under the snapshot lock. */
void pyqemu_vclock_snapshot(PyqemuVclock *vc, PyqemuVclockStatus *out);

/*
 * QEMU_CLOCK_VIRTUAL now: any thread.  Off the vCPU thread this lags by
 * up to the current budget while running; it is exact while waiting.
 */
int64_t pyqemu_vclock_now(PyqemuVclock *vc);

/*
 * The read side of the "state changed" notifier: any thread.  Valid
 * while @vc is referenced; never close it.
 */
int pyqemu_vclock_wake_fd(PyqemuVclock *vc);

/* Clear the notifier; whether it was set.  Any thread. */
bool pyqemu_vclock_wake_clear(PyqemuVclock *vc);

/*
 * Detach: main thread, BQL held; idempotent.  Later grants are
 * refused, the core guard is cleared and the boundary timer freed.
 * vCPUs parked by the object stay paused.  The object stays the
 * machine's child, so no second attach is possible.
 */
void pyqemu_vclock_detach(PyqemuVclock *vc);

/*
 * Test-only hooks (tests/pyqemu/test_vclock.py), fork-private like the
 * rest of this file and not part of the lockstep protocol.  Any thread.
 *
 * pyqemu_vclock_test_hold_park(): while held, the boundary callback
 * enters PARKING without scheduling the park; releasing schedules it.
 * It widens the window between the boundary and the park (T6).
 *
 * pyqemu_vclock_test_inject(): run @what on the main loop, with the
 * BQL, in a bottom half: resume_all_vcpus() (a foreign resume),
 * qemu_system_reset_request() (the reset path's resume),
 * pause_all_vcpus() (a foreign pause, as vm_stop() does), or arm the
 * object's probe timer on QEMU_CLOCK_VIRTUAL at the current time and
 * record when it fires (snapshot probe_*), or notify QEMU_CLOCK_VIRTUAL
 * (under icount: queue no-op work on the first vCPU, as a timer that
 * becomes the earliest does).  False with @errp set after a detach.
 */
#define PYQEMU_VCLOCK_TEST_RESUME   1u
#define PYQEMU_VCLOCK_TEST_RESET    2u
#define PYQEMU_VCLOCK_TEST_PROBE    4u
#define PYQEMU_VCLOCK_TEST_KICK     8u
#define PYQEMU_VCLOCK_TEST_PAUSE    16u

void pyqemu_vclock_test_hold_park(PyqemuVclock *vc, bool hold);
bool pyqemu_vclock_test_inject(PyqemuVclock *vc, unsigned what,
                               Error **errp);

#endif /* PYQEMU_VCLOCK_H */
