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
 * clear, so an unspecified access is non-secure).  A secure access is
 * allowed while "allow-secure" is true and the deny-secure input is low;
 * a non-secure one while "allow-nonsecure" is true and the
 * deny-nonsecure input is low.  The properties are the static policy
 * (e.g. the fixed world of a link window); the inputs are the runtime
 * one, driven by a configuration device (a firewall controller).  The
 * gate migrates the input levels and clears them in its reset (hold
 * phase), as tz-ppc's reset clears its cfg_nonsec/cfg_ap configuration
 * (hw/misc/tz-ppc.c, tz_ppc_reset): after a reset nothing is denied
 * until the controller drives a deny line high again.  A controller
 * that wants a world denied across a reset must re-drive the line after
 * the gate's reset (a pyqemu-peripheral output commits only a change of
 * its level, so such a controller lowers and raises it, or raises it
 * from a state where it was low).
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

/* The unnamed qdev GPIO inputs: a high level denies that world. */
#define PYQEMU_ATTRS_GATE_DENY_SECURE     0
#define PYQEMU_ATTRS_GATE_DENY_NONSECURE  1
#define PYQEMU_ATTRS_GATE_NUM_INPUTS      2

#endif /* PYQEMU_ATTRS_GATE_H */
