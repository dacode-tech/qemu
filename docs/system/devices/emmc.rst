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
by a host file and a byte offset into that file.  The backing files are opened
as raw images.  Reads past the current end of the backing file return ``0xFF``
(erased flash), and sparse holes reported by the host block layer are also
filled with ``0xFF``.

On writes, QEMU performs a read-modify-write at host page granularity for each
host block touched by the guest write.  Existing file data and reported holes
in the block are preserved (holes become ``0xFF``), and unwritten bytes around
the guest data in that host block are filled with ``0xFF`` before the block is
written back.  If a write extends the file past a pre-existing partial host
block, the tail of that block is filled with ``0xFF`` before it becomes
visible.  Thus unwritten neighbours in touched host blocks, including
non-page-aligned, crossing-EOF, crossing-host-block and exact-sector erase
operations, read back as ``0xFF``; the erased fill is persisted in the raw
file.  Writing never preallocates or truncates the backing file to the logical
partition size and untouched host blocks remain sparse, though touched blocks
extend the file in host-page units.

The guarantee for untouched regions between written host blocks depends on the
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
    memory.  Specifying both ``drive`` and ``user-file`` is rejected.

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
    multiple of 512K and at most 8G.

Offsets and sizes must fit in the signed 64-bit block layer range and within
the eMMC EXT_CSD sector count limit.  The user partition must be at least 512K,
a power of two up to 2G, or a multiple of 512 above 2G.  An offset without a
backing file, a missing size with no backing file, or a backing without the
corresponding partition size is a realize-time error.

A partition that is present (non-zero partition size) but has no backing file
is backed by temporary in-memory storage, and QEMU emits a warning that the
corresponding hardware partition is volatile.  RPMB and GP partitions may thus
use separate files or volatile memory independently.  Migration is refused
while any volatile partition is in use; file-backed partition configuration is
not migrated and must match on the destination.  This mode is enabled as soon
as any of the properties above is specified; without them the legacy
concatenated ``drive`` layout described above is used unchanged.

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
