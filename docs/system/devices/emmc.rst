.. SPDX-License-Identifier: GPL-2.0-or-later

==============
eMMC Emulation
==============

Besides SD card emulation, QEMU also offers an eMMC model as found on many
embedded boards. An eMMC, just like an SD card, is connected to the machine
via an SDHCI controller.

Create eMMC Images
==================

A recent eMMC consists of 4 partitions: 2 boot partitions, 1 Replay protected
Memory Block (RPMB), and the user data area. QEMU expects backing images for
the eMMC to contain those partitions concatenated in exactly that order.
However, the boot partitions as well as the RPMB might be absent if their sizes
are configured to zero.

The eMMC specification defines alignment constraints for the partitions. The
two boot partitions must be of the same size. Furthermore, boot and RPMB
partitions must be multiples of 128 KB with a maximum of 32640 KB for each
boot partition and 16384K for the RPMB partition.

The alignment constrain of the user data area depends on its size. Up to 2
GByte, the size must be a power of 2. From 2 GByte onward, the size has to be
multiples of 512 byte.

QEMU is enforcing those alignment rules before instantiating the device.
Therefore, the provided image has to strictly follow them as well. The helper
script ``scripts/mkemmc.sh`` can be used to create compliant images, with or
without pre-filled partitions. E.g., to create an eMMC image from a firmware
image and an OS image with an empty 2 MByte RPMB, use the following command:

.. code-block:: console

    scripts/mkemmc.sh -b firmware.img -r /dev/zero:2M os.img emmc.img

This will take care of rounding up the partition sizes to the next valid value
and will leave the RPMB and the second boot partition empty (zeroed).

Adding eMMC Devices
===================

An eMMC is either automatically created by a machine model (e.g. Aspeed boards)
or can be user-created when using a PCI-attached SDHCI controller. To
instantiate the eMMC image from the example above in a machine without other
SDHCI controllers while assuming that the firmware needs a boot partitions of
1 MB, use the following options:

.. code-block:: console

    -drive file=emmc.img,if=none,format=raw,id=emmc-img
    -device sdhci-pci
    -device emmc,drive=emmc-img,boot-partition-size=1048576,rpmb-partition-size=2097152

Separate Partition Backing Files
================================

Instead of one concatenated image, each eMMC hardware partition can be backed
by a host file and a byte offset into that file.  Files given through the
per-partition ``*-file`` properties are always opened as raw images.  Reads
past the current end of the backing file return ``0xFF`` (erased flash), and
sparse holes reported by the host block layer are also filled with ``0xFF``.

On writes, QEMU performs a read-modify-write of each host page touched by the
guest write, using the host page size returned by
``qemu_real_host_page_size()``.  Existing non-hole file data is preserved;
holes and bytes beyond the previous end of file are filled with ``0xFF``.
Unwritten bytes around the guest data in the rewritten pages are filled with
``0xFF`` before the pages are written back.  If a write extends the file past
a pre-existing partial host page, the tail of that page is filled with
``0xFF`` before it becomes visible.  Thus unwritten neighbours in touched host
pages, including non-page-aligned, crossing-EOF, crossing-page and
exact-sector erase operations, read back as ``0xFF``; the erased fill is
persisted in the raw file.  Writing never preallocates or truncates the
backing file to the logical partition size and untouched host pages remain
sparse, though touched pages extend the file in host-page units.

The host filesystem may use an allocation unit larger than the host page, so
touching one page can allocate storage at the filesystem's coarser granularity.
If that changes how the block layer reports neighbouring unwritten ranges (for
example, no longer reporting them as holes), those ranges can read back as
allocated zeros (``0x00``) rather than ``0xFF``; see the caveat below.

Each guest write rewrites every touched host page, so sequential sub-page
writes produce repeated read-modify-write cycles of the same page.  Coalescing
or caching the page buffer across writes is not implemented: a cached buffer
would need explicit invalidation for interleaved partitions, erase commands and
external file changes, and the optimisation is deferred until write
amplification is measured on a real workload.  The current per-write cost is a
known performance limitation, not a correctness issue.

The guarantee for untouched regions between written host pages depends on the
host block layer reporting sparse holes: on filesystems that do not reliably
report holes, or for pre-existing sparse images whose holes or allocated zero
regions are not reported as holes, those untouched regions may read as zero.
Existing allocated zero bytes are treated as guest data, not erased flash.
There is no sidecar metadata file and no custom on-disk format.

The following properties select this mode:

``user-file``, ``user-offset``, ``user-size``
    Backing file, byte offset and logical size of the user data area.  If
    ``user-size`` is zero, the size is derived from the backing file length
    minus ``user-offset``.  If ``user-file`` is omitted, the ``drive`` property
    is used as the user backing (starting at ``user-offset``) when present;
    otherwise ``user-size`` must be set and the user area is backed by volatile
    memory.  Specifying both ``drive`` and ``user-file`` is rejected.  A
    ``drive`` used as user backing in this mode must resolve to a raw format
    node over protocol/file nodes (filter nodes above it are skipped);
    non-raw formats, including a raw node wrapping a non-raw format, are
    rejected because their zero clusters cannot be distinguished from erased
    holes.

``boot1-file``, ``boot1-offset``, ``boot2-file``, ``boot2-offset``
    Backing files and offsets for the two boot partitions.  Their logical size
    is ``boot-partition-size``, which must be non-zero to configure boot
    partition backings.

``rpmb-file``, ``rpmb-offset``
    Backing file and offset for the RPMB partition.  Its logical size is
    ``rpmb-partition-size``, which must be non-zero to configure an RPMB
    backing.

``gpp1-file`` ... ``gpp4-file``, ``gpp1-offset`` ... ``gpp4-offset``,
``gpp1-size`` ... ``gpp4-size``
    Optional general purpose partitions.  If the size is zero it is derived
    from the backing file length minus the offset.  The size must be a
    multiple of 512K and is bounded by the EXT_CSD sector count limit; the
    24-bit ``GP_SIZE_MULT`` field (in 512K units) can represent the whole
    allowed range.

Offsets and sizes must fit in the signed 64-bit block layer range and within
the eMMC EXT_CSD sector count limit.  The user partition must be at least 512K,
a power of two up to 2G, or a multiple of 512 above 2G.  An offset without a
backing file, a missing size with no backing file, or a backing without the
corresponding partition size is a realize-time error.

A partition that is present (non-zero partition size) but has no backing file
is backed by temporary in-memory storage, and QEMU emits a warning that the
corresponding hardware partition is volatile.  RPMB and GP partitions may thus
use separate files or volatile memory independently.  Migration is refused
while any volatile partition is in use.  File-backed partitions do not block
migration, but the backing files themselves are not migrated and their
configuration must match on the destination.  RPMB commands always access
the RPMB partition regardless of the currently selected partition; in the
legacy concatenated layout that partition starts at the fixed offset after the
two boot partitions (``2 * boot-partition-size``), while in separate-partition
mode the ``rpmb-file`` and ``rpmb-offset`` mapping is used.  This mode is
enabled as soon as any of the properties above is specified; without them the
legacy concatenated ``drive`` layout described above is used unchanged.

The ``*-file`` properties open private anonymous raw block backends; they are
not addressable as named block nodes through ``-blockdev`` or QMP, and the
backing files are not opened through the ``-drive`` property machinery.  This
is a known limitation relative to upstream QEMU's usual block backend model,
which would expect each backing to be supplied as a ``drive``/``-blockdev``
node.

For example, to place BOOT1, BOOT2 and the user area in separate files:

.. code-block:: console

    -device emmc,boot-partition-size=1048576,rpmb-partition-size=2097152,\
        boot1-file=boot.img,boot1-offset=0,\
        boot2-file=boot.img,boot2-offset=1048576,\
        user-file=user.img,user-offset=0,user-size=4294967296

RPMB Authentication Key
=======================

A private shared key is used for authenticating requests of the host to the
RPMB. A real eMMC stores this persistently and permits no reprogramming once it
is set. QEMU emulates key programming but does not persist the key state
across restarts. To emulate the state "key is set", the eMMC can be created
with a user-provided key via the ``auth-key`` property:

.. code-block:: console

    -device emmc,[...],auth-key=D3EB3EC36E334C9F988CE2C0B85954610D2BCF8664844DF2AB56E6C61BB701E4

This sets the well-known test key of OP-TEE on emmc device creation. In case an
eMMC is instantiated by the machine model already:

.. code-block:: console

    -global emmc.auth-key=D3EB3EC36E334C9F988CE2C0B85954610D2BCF8664844DF2AB56E6C61BB701E4

A key always consists of 32 bytes that have to be encoded as hex numbers,
left-padding with zeros as needed.
