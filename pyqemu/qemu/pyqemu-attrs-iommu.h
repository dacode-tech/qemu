/*
 * The pyqemu-attrs-iommu device type: a transaction-attribute filter in
 * front of a RAM, as an IOMMU port (D65, D72; qemu:U395)
 *
 * Fork-only, private to the Python extensions: the type lives in the
 * shared core libpyqemu-core.so next to pyqemu-attrs-gate.c.  It is the
 * IOMMU form of pyqemu-attrs-gate (pyqemu-attrs-gate.h): the same
 * filter rule, the same deny inputs, the same reset and the same
 * controller contract, but its upstream is an IOMMU memory region in
 * the pattern of the STM32MP1 ETZPC TZMA ports (hw/misc/stm32mp1_etzpc.c)
 * and of tz-mpc, so a RAM behind it stays a RAM for a world allowed
 * both directions: such an access is translated to the memory itself, a
 * vCPU executes code from it on the TCG fast path, a ROM loader writes
 * it and a DMA master maps it directly.  A world allowed one direction
 * only (e.g. STM32MP1 DECPROT 0b01, non-secure read only) and a refused
 * world go through the port's filter region instead (below): the reads
 * and fetches allowed there are forwarded on the slow, MMIO path.  Use
 * it in front of a memory; pyqemu-attrs-gate stays the gate of an MMIO
 * peripheral (whose accesses are slow path anyway).
 *
 * One sysbus MMIO region (the upstream, mmio 0, "size" bytes, a non-zero
 * multiple of 4 KiB) forwards to the "downstream" memory region at the
 * same offset, with the same MemTxAttrs.
 *
 * The filter: the security world of an access is attrs.secure (set:
 * secure; clear: non-secure; MEMTXATTRS_UNSPECIFIED has it clear, so an
 * unspecified access is non-secure, the D72 rule of pyqemu-attrs-gate,
 * not the exception of the ETZPC TZMA ports).  A world may read while
 * its world-only deny input and its "deny-<world>-read" input are low,
 * and write while its world-only input and its "deny-<world>-write"
 * input are low.  The inputs, their names and their numbers are those
 * of pyqemu-attrs-gate:
 * - unnamed GPIO input 0 (deny-secure) and 1 (deny-nonsecure): a high
 *   level denies that world in both directions;
 * - the named one-line GPIO inputs "deny-secure-read",
 *   "deny-secure-write", "deny-nonsecure-read" and
 *   "deny-nonsecure-write": a high level denies that world in that
 *   direction only.
 * A refused access fails with MEMTX_ERROR (a bus error) and never
 * reaches the downstream.
 *
 * The port has one IOMMU index per world (0 secure, 1 non-secure), a
 * 4 KiB granule, and translates each page per index:
 * - the world may read and write: to the downstream (the fast path);
 * - otherwise: to a filter region of the device, which checks the
 *   direction of each access at access time and forwards a permitted
 *   one to the downstream through an AddressSpace (the slow, MMIO
 *   path).  A world denied both directions only sees bus errors there;
 *   a world denied one direction (DECPROT 0b01: non-secure read only)
 *   reads, and executes, through MMIO.  The TCG IOTLB translates
 *   without a direction, so a per-direction permission cannot be put
 *   in the translation itself.
 * Any change of an input level, the reset and an incoming migration
 * unmap every translation of both indices, so a vCPU TLB never keeps a
 * permission that no longer holds.
 *
 * Reset (hold phase) clears every input level, as pyqemu-attrs-gate
 * does (the tz-ppc precedent): a controller that wants a world or a
 * direction denied across a reset re-drives its line after the hold
 * phase (the STM32MP1 ETZPC does so in its reset exit phase, U361).
 * Between the two the port is open to both worlds.  A system reset runs
 * every enter phase, then every hold phase, then every exit phase, the
 * hold phases in the order the reset handlers were registered: the
 * sysbus tree (this port among it) is registered by
 * qdev_machine_creation_done() before rom_reset(), so the ROM blobs
 * (the images of "-device loader,file=", ELF or raw, and the other
 * loaders' blobs) are written after the port cleared its levels and
 * reach the RAM, at the first reset and at every later one, whatever
 * the controller's configuration before or after the reset.  The
 * "-device loader,data=" write is a legacy handler registered at the
 * loader's realize, before the sysbus tree: it runs before the port's
 * hold phase and sees the levels of before the reset (all low at the
 * first reset).
 *
 * Migration: all six levels, always (a new type: no older stream);
 * the load unmaps the translations.
 *
 * Lifecycle: realize checks the properties and creates the upstream,
 * the filter region and two heap-allocated AddressSpaces (downstream,
 * filter; an RCU reader may outlive the unrealize).  Unrealize unmaps
 * the upstream and frees the AddressSpaces after an RCU grace period.
 * As with tz-mpc and the TZMA ports, a vCPU that used the port holds
 * an IOMMU notifier on it, so the device is not unrealized once the
 * guest has run (no hot-unplug); unrealize covers the construction-time
 * teardown.  The inputs are driven and the accesses made under the BQL;
 * the translate path reads the levels without a lock, as tz-mpc reads
 * its LUT, and an input change unmaps after the change.
 *
 * The "blocked" and "forwarded" counters (read-only QOM properties,
 * tests and inspection only, neither reset nor migrated) count the
 * accesses the filter region refused and forwarded; an access on the
 * fast path is not counted.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef PYQEMU_ATTRS_IOMMU_H
#define PYQEMU_ATTRS_IOMMU_H

#define TYPE_PYQEMU_ATTRS_IOMMU "pyqemu-attrs-iommu"
#define TYPE_PYQEMU_ATTRS_IOMMU_MEMORY_REGION \
    "pyqemu-attrs-iommu-memory-region"

/* The translation granule */
#define PYQEMU_ATTRS_IOMMU_GRANULE 0x1000

/* The IOMMU indices */
#define PYQEMU_ATTRS_IOMMU_IDX_SECURE     0
#define PYQEMU_ATTRS_IOMMU_IDX_NONSECURE  1

/* The unnamed GPIO inputs (as pyqemu-attrs-gate) */
#define PYQEMU_ATTRS_IOMMU_DENY_SECURE     0
#define PYQEMU_ATTRS_IOMMU_DENY_NONSECURE  1
#define PYQEMU_ATTRS_IOMMU_NUM_INPUTS      2

/* The named one-line GPIO inputs (as pyqemu-attrs-gate) */
#define PYQEMU_ATTRS_IOMMU_DENY_SECURE_READ      "deny-secure-read"
#define PYQEMU_ATTRS_IOMMU_DENY_SECURE_WRITE     "deny-secure-write"
#define PYQEMU_ATTRS_IOMMU_DENY_NONSECURE_READ   "deny-nonsecure-read"
#define PYQEMU_ATTRS_IOMMU_DENY_NONSECURE_WRITE  "deny-nonsecure-write"

#endif /* PYQEMU_ATTRS_IOMMU_H */
