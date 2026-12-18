/*
 * icount - Instruction Counter API
 * CPU timers state API
 *
 * Copyright 2020 SUSE LLC
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef EXEC_ICOUNT_H
#define EXEC_ICOUNT_H

/**
 * ICountMode: icount enablement state:
 *
 * @ICOUNT_DISABLED: Disabled - Do not count executed instructions.
 * @ICOUNT_PRECISE: Enabled - Fixed conversion of insn to ns via "shift" option
 * @ICOUNT_ADAPTATIVE: Enabled - Runtime adaptive algorithm to compute shift
 */
typedef enum {
    ICOUNT_DISABLED = 0,
    ICOUNT_PRECISE,
    ICOUNT_ADAPTATIVE,
} ICountMode;

#ifdef CONFIG_TCG
extern ICountMode use_icount;
#define icount_enabled() (use_icount)
#else
#define icount_enabled() ICOUNT_DISABLED
#endif

/* Protect the CONFIG_USER_ONLY test vs poisoning. */
#if defined(COMPILING_PER_TARGET) || defined(COMPILING_SYSTEM_VS_USER)
# ifdef CONFIG_USER_ONLY
#  undef  icount_enabled
#  define icount_enabled() ICOUNT_DISABLED
# endif
#endif

/*
 * Update the icount with the executed instructions. Called by
 * cpus-tcg vCPU thread so the main-loop can see time has moved forward.
 */
void icount_update(CPUState *cpu);

/* get raw icount value */
int64_t icount_get_raw(void);

/* return the virtual CPU time in ns, based on the instruction counter. */
int64_t icount_get(void);
/*
 * convert an instruction counter value to ns, based on the icount shift.
 * This shift is set as a fixed value with the icount "shift" option
 * (precise mode), or it is constantly approximated and corrected at
 * runtime in adaptive mode.
 */
int64_t icount_to_ns(int64_t icount);

/**
 * icount_configure: configure the icount options, including "shift"
 * @opts: Options to parse
 * @errp: pointer to a NULL-initialized error object
 *
 * Return: true on success, else false setting @errp with error
 */
bool icount_configure(QemuOpts *opts, Error **errp);

/* used by tcg vcpu thread to calc icount budget */
int64_t icount_round(int64_t count);

/* if the CPUs are idle, start accounting real time to virtual clock. */
void icount_start_warp_timer(void);
void icount_account_warp_timer(void);
void icount_notify_exit(void);

/* Whether icount was configured with sleep=on (the default). */
bool icount_sleep_enabled(void);

/**
 * icount_set_time_horizon: bound QEMU_CLOCK_VIRTUAL under icount
 * @horizon_ns: absolute QEMU_CLOCK_VIRTUAL time, >= 0; INT64_MAX
 *              removes the bound
 *
 * While a horizon is set, the icount instruction budget and the idle
 * warp never take QEMU_CLOCK_VIRTUAL past @horizon_ns (the last budget
 * is rounded up to a whole instruction, so the clock may stop up to
 * 2^shift - 1 ns past it), and the round-robin vCPU thread does not
 * re-enable QEMU_CLOCK_VIRTUAL for a vCPU that cannot run: only
 * resume_all_vcpus() does.  Without a horizon (the default) nothing
 * changes.  The caller owns the clock's progress: it must raise the
 * horizon, or the guest stops at it.
 *
 * Must be called with the BQL held; the horizon is read with
 * qatomic_read() from any thread.  A caller that only raises the
 * horizon makes a stale read conservative.
 */
void icount_set_time_horizon(int64_t horizon_ns);

/* The current horizon, INT64_MAX if none; any thread. */
int64_t icount_get_time_horizon(void);

/**
 * icount_clamp_to_horizon: limit a relative deadline to a horizon
 * @deadline: relative deadline in ns, negative for none
 * @now: the current QEMU_CLOCK_VIRTUAL time
 * @horizon: an absolute horizon, INT64_MAX for none
 *
 * Return: @deadline unchanged without a horizon; otherwise the time
 * left until @horizon (0 at or past it) if that is sooner than
 * @deadline or @deadline is negative, else @deadline.
 */
static inline int64_t icount_clamp_to_horizon(int64_t deadline, int64_t now,
                                              int64_t horizon)
{
    uint64_t left;

    if (horizon == INT64_MAX) {
        return deadline;
    }
    if (now >= horizon) {
        return 0;
    }
    left = (uint64_t)horizon - (uint64_t)now;
    if (left > INT64_MAX) {
        left = INT64_MAX;
    }
    if (deadline < 0 || (uint64_t)deadline > left) {
        return left;
    }
    return deadline;
}

#endif /* EXEC_ICOUNT_H */
