/*
 * The pyqemu-attrs-gate device type: a generic transaction-attribute
 * filter in front of a memory region (D72, D65)
 *
 * Fork-only, private to the Python extensions: the type lives in the
 * shared core libpyqemu-core.so next to pyqemu-peripheral.c.  See
 * .agents/knowledge/patterns/interconnect-protocol.md (U357 record) and
 * python-peripheral-api.md section 10 (U357 implementation notes).
 *
 * One sysbus MMIO region (the upstream, mmio 0, "size" bytes) forwards
 * every access that the filter allows to the "downstream" memory region,
 * at the same offset and with the same MemTxAttrs, through an
 * AddressSpace rendered from it.  A blocked access never reaches the
 * downstream: it fails with MEMTX_ERROR, or with "raz-wi" reads as zero
 * and ignores the write (MEMTX_OK).
 *
 * The filter is on the security world of the access: attrs.secure set is
 * a secure access, clear a non-secure one (MEMTXATTRS_UNSPECIFIED has it
 * clear, so an unspecified access is non-secure), and on its direction
 * (read or write).  A secure access is allowed while "allow-secure" is
 * true, the deny-secure input is low and the "deny-secure-read" (for a
 * read) or "deny-secure-write" (for a write) input is low; a non-secure
 * one likewise with "allow-nonsecure", deny-nonsecure and
 * "deny-nonsecure-read"/"deny-nonsecure-write".  A high level on any of
 * the inputs that apply denies; all of them low leave the decision to
 * the properties.  The properties are the static policy (e.g. the fixed
 * world of a link window); the inputs are the runtime one, driven by a
 * configuration device (a firewall controller).
 *
 * The inputs:
 * - unnamed GPIO input 0 (deny-secure) and 1 (deny-nonsecure): a high
 *   level denies that world in both directions (the world-only inputs
 *   of the first version, unchanged);
 * - the named GPIO inputs "deny-secure-read", "deny-secure-write",
 *   "deny-nonsecure-read" and "deny-nonsecure-write", one line each
 *   (index 0): a high level denies that world in that direction only.
 * Every input has its own level; the levels are or-ed, so a controller
 * may drive either kind, or both, without the lines interfering.
 *
 * Mapping a firewall controller that exports, per protected peripheral,
 * a deny-secure line and separate deny-nonsecure-read and
 * deny-nonsecure-write lines: its deny-secure to unnamed input 0, its
 * deny-nonsecure-read to "deny-nonsecure-read" and its
 * deny-nonsecure-write to "deny-nonsecure-write".  A configuration "non-
 * secure read allowed, write secure only" then raises only the
 * controller's deny-nonsecure-write line, and the gate passes
 * non-secure reads while it refuses non-secure writes.  A controller
 * with world-only lines keeps using unnamed inputs 0 and 1.
 *
 * The gate migrates the input levels and clears all of them in its reset
 * (hold phase), as tz-ppc's reset clears its cfg_nonsec/cfg_ap
 * configuration (hw/misc/tz-ppc.c, tz_ppc_reset): after a reset nothing
 * is denied until the controller drives a deny line high again.  A
 * controller that wants a world or a direction denied across a reset
 * must re-drive the line after the gate's reset hold phase: the C ETZPC
 * does so in its reset exit phase (U361), and a pyqemu-peripheral
 * drives every IRQ output again at its committed level in its reset
 * exit phase (U388), so a deny line its Python model keeps high denies
 * again as soon as the reset ends, with no change of level.
 *
 * Migration: the levels of the unnamed inputs are always sent (the
 * stream of the first version, unchanged); those of the named inputs in
 * the subsection "pyqemu-attrs-gate/direction", sent only while one of
 * them is high.  The load first clears the named levels (pre_load), so
 * a stream without the subsection, including one of the first version,
 * leaves them all low even where the destination's reset had a
 * controller drive them high; a controller does not re-drive its lines
 * after an incoming migration.
 *
 * The "blocked" and "forwarded" counters are read-only QOM properties
 * for tests and inspection only: they are not guest state, so they are
 * neither reset nor migrated.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef PYQEMU_ATTRS_GATE_H
#define PYQEMU_ATTRS_GATE_H

#define TYPE_PYQEMU_ATTRS_GATE "pyqemu-attrs-gate"

/*
 * The unnamed qdev GPIO inputs: a high level denies that world in both
 * directions.
 */
#define PYQEMU_ATTRS_GATE_DENY_SECURE     0
#define PYQEMU_ATTRS_GATE_DENY_NONSECURE  1
#define PYQEMU_ATTRS_GATE_NUM_INPUTS      2

/*
 * The named qdev GPIO inputs (one line each): a high level denies that
 * world in that direction.
 */
#define PYQEMU_ATTRS_GATE_DENY_SECURE_READ      "deny-secure-read"
#define PYQEMU_ATTRS_GATE_DENY_SECURE_WRITE     "deny-secure-write"
#define PYQEMU_ATTRS_GATE_DENY_NONSECURE_READ   "deny-nonsecure-read"
#define PYQEMU_ATTRS_GATE_DENY_NONSECURE_WRITE  "deny-nonsecure-write"

#endif /* PYQEMU_ATTRS_GATE_H */
