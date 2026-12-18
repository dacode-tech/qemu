/*
 * The icount time-horizon clamp (icount_clamp_to_horizon)
 *
 * The arithmetic that the core guard of include/exec/icount.h applies
 * to the icount budget and the idle warp: unchanged without a horizon,
 * never past it with one, no signed overflow at the extremes.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "exec/icount.h"

#define NONE INT64_MAX

static void test_unset(void)
{
    /* without a horizon the deadline is returned as is, even "none" */
    g_assert_cmpint(icount_clamp_to_horizon(-1, 0, NONE), ==, -1);
    g_assert_cmpint(icount_clamp_to_horizon(0, 100, NONE), ==, 0);
    g_assert_cmpint(icount_clamp_to_horizon(INT32_MAX, 100, NONE), ==,
                    INT32_MAX);
    g_assert_cmpint(icount_clamp_to_horizon(INT64_MAX, INT64_MAX - 1, NONE),
                    ==, INT64_MAX);
}

static void test_clamp(void)
{
    /* a sooner deadline wins */
    g_assert_cmpint(icount_clamp_to_horizon(10, 100, 200), ==, 10);
    /* the horizon caps a later one and replaces "no timer" */
    g_assert_cmpint(icount_clamp_to_horizon(500, 100, 200), ==, 100);
    g_assert_cmpint(icount_clamp_to_horizon(-1, 100, 200), ==, 100);
    /* exactly at the horizon */
    g_assert_cmpint(icount_clamp_to_horizon(100, 100, 200), ==, 100);
    /* at or past the horizon there is no budget and no warp */
    g_assert_cmpint(icount_clamp_to_horizon(10, 200, 200), ==, 0);
    g_assert_cmpint(icount_clamp_to_horizon(-1, 207, 200), ==, 0);
    g_assert_cmpint(icount_clamp_to_horizon(0, 300, 200), ==, 0);
    /* a horizon of 0 */
    g_assert_cmpint(icount_clamp_to_horizon(-1, 0, 0), ==, 0);
}

static void test_extremes(void)
{
    /* the largest attached horizon (INT64_MAX - 1) */
    g_assert_cmpint(icount_clamp_to_horizon(-1, 0, INT64_MAX - 1), ==,
                    INT64_MAX - 1);
    g_assert_cmpint(icount_clamp_to_horizon(INT64_MAX, 1, INT64_MAX - 1), ==,
                    INT64_MAX - 2);
    /* a negative now must not overflow the subtraction */
    g_assert_cmpint(icount_clamp_to_horizon(-1, INT64_MIN, INT64_MAX - 1),
                    ==, INT64_MAX);
    g_assert_cmpint(icount_clamp_to_horizon(5, INT64_MIN, 0), ==, 5);
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);
    g_test_add_func("/icount-horizon/unset", test_unset);
    g_test_add_func("/icount-horizon/clamp", test_clamp);
    g_test_add_func("/icount-horizon/extremes", test_extremes);
    return g_test_run();
}
