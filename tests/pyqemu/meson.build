# SPDX-License-Identifier: GPL-2.0-or-later

# Smoke test of the Python extension qemu._qemu_<target>: it imports the
# module from the build tree, next to the source tree's python/qemu, in
# a child process and runs its smoke().  Run: meson test --suite pyqemu
# pyqemu_extensions is empty unless have_pyqemu.

# The environment of the tests that import an extension.  Under
# --enable-asan the extension is instrumented and the Python interpreter
# is not, so the ASan runtime must come first in the child's library
# list: GCC's shared libasan is preloaded.  Python and the QOM type
# table are never freed, so there is no leak check.  Without a
# preloadable runtime these tests are not defined.
pyqemu_test_env = environment()
pyqemu_import_tests = pyqemu_extensions
if get_option('asan') and pyqemu_extensions.keys().length() > 0
  # not "cc": tests/tcg reuses that name
  pyqemu_cc = meson.get_compiler('c')
  pyqemu_libasan = run_command(pyqemu_cc.cmd_array(),
                               '-print-file-name=libasan.so',
                               check: false).stdout().strip()
  if pyqemu_cc.get_id() == 'gcc' and fs.is_absolute(pyqemu_libasan) and \
     fs.exists(pyqemu_libasan)
    pyqemu_test_env.set('LD_PRELOAD', pyqemu_libasan)
    pyqemu_test_env.set('ASAN_OPTIONS', 'detect_leaks=0:abort_on_error=1')
  else
    warning('pyqemu: no preloadable ASan runtime for ' +
            pyqemu_cc.get_id() +
            '; the tests that import the extension are not defined')
    pyqemu_import_tests = {}
  endif
endif
if get_option('ubsan')
  pyqemu_test_env.set('UBSAN_OPTIONS', 'halt_on_error=1:print_stacktrace=1')
endif

foreach target, info : pyqemu_import_tests
  test('pyqemu-smoke-' + target, python,
       args: [files('smoke.py'),
              '--pkgdir', meson.project_build_root() / 'pyqemu',
              '--srcdir', meson.project_source_root() / 'python',
              '--module', info['module'],
              '--target', info['name'],
              '--expect', info['ext'].full_path()],
       depends: info['ext'],
       env: pyqemu_test_env,
       suite: 'pyqemu')
endforeach

# The shared core (D23): the symbol check of the core and each
# extension (exports, duplicates, stubs, the symbols the core leaves to
# the extension), and one target per process.  ldd -r is the glibc
# loader's, so the symbol check is Linux-only.
pyqemu_readelf = find_program('readelf', required: false)
if host_os == 'linux' and pyqemu_readelf.found()
  foreach target, info : pyqemu_extensions
    test('pyqemu-symbols-' + target, python,
         args: [files('check_symbols.py'),
                '--nm', pyqemu_nm, '--readelf', pyqemu_readelf,
                '--module', info['module'],
                '--core', pyqemu_core,
                '--core-objs', pyqemu_core_objs] + pyqemu_core_whole +
               ['--ext', info['ext'],
                '--ext-objs'] + info['objs'] +
               ['--stubs'] + info['stubs'],
         depends: [pyqemu_core, pyqemu_core_objs, info['ext']] +
                  info['objs'] + info['stubs'] + pyqemu_core_whole,
         suite: 'pyqemu')
  endforeach
endif
# QOM module init of one extension in a fresh process: no type is
# registered twice and the machine classes are the ones that
# qemu-system-<target> -machine help lists, without its alias lines,
# plus the fork's pyqemu-board of the shared core (D20, M1).  The help
# list omits machines with MachineClass::hide_from_help set (the
# TEST_DEVICES harness machines), while their classes are still
# registered.  The counts follow the configured boards; update them
# with the Kconfig defaults.  A target without a count has no test.
pyqemu_machine_classes = {
  'arm-softmmu': 102,
  'aarch64-softmmu': 116,
}
foreach target, info : pyqemu_import_tests
  if target in pyqemu_machine_classes
    test('pyqemu-qom-init-' + target, python,
         args: [files('qom_init.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module'],
                '--target', info['name'],
                '--machines', pyqemu_machine_classes[target].to_string()],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu')
  endif
endforeach
# QOM objects of a machine family.  qom_object (U13) checks the
# lifecycle and the ownership/error rules; prototype (U14) is the
# qemu-old scenario ported to the low-level module.  Both create a
# machine object of the newest versioned class of the named family in a
# fresh process.  Run them under --enable-asan --enable-ubsan.  A target
# without an entry has no test.
pyqemu_machine_prefixes = {
  'arm-softmmu': 'virt',
  'aarch64-softmmu': 'virt',
}
foreach target, info : pyqemu_import_tests
  if target in pyqemu_machine_prefixes
    test('pyqemu-qom-object-' + target, python,
         args: [files('qom_object.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module'],
                '--target', info['name'],
                '--machine', pyqemu_machine_prefixes[target]],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu')
    test('pyqemu-prototype-' + target, python,
         args: [files('prototype.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module'],
                '--target', info['name'],
                '--machine', pyqemu_machine_prefixes[target]],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu')
  endif
endforeach
# The pyqemu-board machine and its construction hook (U16): the private
# construction driver boots it in a fresh process per scenario, with a
# no-op hook and with raising hooks.  The device is an unrealized
# device type of the target that a raising hook parents.  A target
# without an entry has no test.
pyqemu_hook_devices = {
  'arm-softmmu': 'pl011',
  'aarch64-softmmu': 'pl011',
}
foreach target, info : pyqemu_import_tests
  if target in pyqemu_hook_devices
    test('pyqemu-m1-hook-' + target, python,
         args: [files('m1_hook.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module'],
                '--target', info['name'],
                '--datadir', meson.project_build_root() / 'pc-bios',
                '--device', pyqemu_hook_devices[target]],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu')
  endif
endforeach
# The high-level Machine, CPU and Memory of pyqemu.board (U17): the
# stored verify (create, read the PC, reset, close), a CPU realize
# failure (D26) and the machine property allowlist (D27), each in a
# fresh process.  The CPU is a type of the target, and the property
# makes its realize fail.  A target without an entry has no test.
pyqemu_highlevel_cpus = {
  'arm-softmmu': ['cortex-a15-arm-cpu', 'neon=false'],
  'aarch64-softmmu': ['cortex-a15-arm-cpu', 'neon=false'],
}
foreach target, info : pyqemu_import_tests
  if target in pyqemu_highlevel_cpus
    test('pyqemu-highlevel-' + target, python,
         args: [files('highlevel.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--srcdir', meson.project_source_root(),
                '--target', info['name'],
                '--cpu', pyqemu_highlevel_cpus[target][0],
                '--bad-cpu-prop', pyqemu_highlevel_cpus[target][1]],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu')
  endif
endforeach
# The MemoryRegion bridge of Python peripherals (U27): the scenarios of
# test_peripheral.py, run without pytest (the script's own runner), each
# machine in a fresh child process.  The same Arm targets as above.
foreach target, info : pyqemu_import_tests
  if target in pyqemu_highlevel_cpus
    test('pyqemu-peripheral-' + target, python,
         args: [files('test_peripheral.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 300)
  endif
endforeach
# The generic SVD-backed register block (U257): pyqemu.regblock's
# descriptor and the pyqemu-regblock device through
# Machine.add_register_block (reset, read/write, byte lanes, an
# uncovered access warned, not faulted), compared with the Python model
# RegisterDispatcher; one machine in a fresh child process.  U261: a QMP
# migration roundtrip (source, matching destination, three mismatched
# destinations), one child process each.  U266: per-register/field
# Python hooks against the same model in one more child, and the
# callback-cost measurement of regblock_bench.py with small counts
# (seven children; timings reported, not asserted).  U276: two more
# children, the state after the close release and a finalizer inside
# the close loop.  U280: a QMP migration roundtrip of a hooked block
# with declared hook state and its failure paths (fourteen children).
foreach target, info : pyqemu_import_tests
  if target in pyqemu_highlevel_cpus
    test('pyqemu-regblock-' + target, python,
         args: [files('test_regblock.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 180)
  endif
endforeach
# The ROM, alias and container helpers (U256): a U21 memory map built
# with Machine.add_rom/add_alias/add_container (ROM read-only, alias
# windows, a register block in a container, priorities, refusals); one
# machine in a fresh child process.
foreach target, info : pyqemu_import_tests
  if target in pyqemu_highlevel_cpus
    test('pyqemu-memory-' + target, python,
         args: [files('test_memory.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 180)
  endif
endforeach
# Address-space views and link-valued properties (D65): two views over
# the system memory bound to an Arm CPU's "memory" and "secure-memory"
# links, secure-only RAM reachable through the secure view only (host
# and guest), transaction attributes, refusals and teardown; one machine
# per fresh child process.  AArch32 only (an A15 with EL3).
foreach target, info : pyqemu_import_tests
  if target == 'arm-softmmu'
    test('pyqemu-secure-view-' + target, python,
         args: [files('test_secure_view.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 180)
  endif
endforeach
# Firmware loading into a view (D68, D79; U442): raw and ELF images
# loaded into a secure-only view with pyqemu_board_load() (Machine.load,
# View.load), the address offsets, the reload at system reset and the
# refusals; one machine per fresh child process.  Generic: no CPU.
foreach target, info : pyqemu_import_tests
  test('pyqemu-firmware-load-' + target, python,
       args: [files('test_firmware_load.py'),
              '--pkgdir', meson.project_build_root() / 'pyqemu',
              '--module', info['module']],
       depends: info['ext'],
       env: pyqemu_test_env,
       suite: 'pyqemu',
       timeout: 180)
endforeach
# A machine built from a Python machine IR (U24): pyqemu.construct's
# alias resolution, overrides, validation pass and plan (pure Python),
# and one machine lowered from the IR in a fresh child process (an ELF
# firmware through the loader device, an SVD-backed register block with
# unmodelled registers, a Python peripheral, clocks, IRQ/GPIO links and
# the memory map), its guest run to a PSCI power-off.
foreach target, info : pyqemu_import_tests
  if target in pyqemu_highlevel_cpus
    test('pyqemu-construct-' + target, python,
         args: [files('test_construct.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 180)
  endif
endforeach
# The STM32MP157C-DK2 L3 machine file (E11 W4, U368), built in a child
# process: secure/non-secure views, DDR aliases, D74 ready values, RCC,
# over a hand-written synthetic SVD, and over the pinned ST SVD when
# PYQEMU_STM32MP157_SVD or the user input cache has it (D22, D76).
foreach target, info : pyqemu_import_tests
  if target == 'arm-softmmu'
    test('pyqemu-stm32mp157c-dk2-' + target, python,
         args: [files('test_stm32mp157c_dk2.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 300)
  endif
endforeach
# The STM32MP157C-DK2 direct-boot variant (D69, D78; U417), built in a
# child process: DDR as plain RAM at 0xC0000000, no TZC, the reset-secure
# targets open, RCC_BDCR preconfigured, a guest kernel loaded by the
# generic direct boot that wakes CPU1 by PSCI and powers off, and a
# system reset that restores the images and registers.
foreach target, info : pyqemu_import_tests
  if target == 'arm-softmmu'
    test('pyqemu-stm32mp157c-direct-' + target, python,
         args: [files('test_stm32mp157c_direct.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 300)
  endif
endforeach
# The multi-CPU pyqemu-board (D67): two Cortex-A7 CPUs, a15mpcore_priv
# (num-cpu=2) and an A32 ELF; CPU1 writes MPIDR and acknowledges CPU0's
# SGI, RAM is checked after shutdown, under MTTCG and under icount RR.
foreach target, info : pyqemu_import_tests
  if target in pyqemu_highlevel_cpus
    test('pyqemu-smp-' + target, python,
         args: [files('test_smp.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 180)
  endif
endforeach
# The RTC policy (U48, D5): pyqemu.rtc.RTCPolicy, its validation before
# launch, and the guest PL031 of spawned and local pyqemu-board machines
# under the emulated (non-zero epoch offset, reset, restart, shared
# captured epoch) and host policies; run without pytest.
foreach target, info : pyqemu_import_tests
  if target in pyqemu_highlevel_cpus
    test('pyqemu-rtc-' + target, python,
         args: [files('test_rtc.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 180)
  endif
endforeach
# The virtual-clock hook (U216, virtual-clock-hook.md): the core guard
# of QEMU_CLOCK_VIRTUAL under icount (T9) and the C side of the
# pyqemu-vclock object (T1, T5, T6, attach validation, failures,
# detach), each machine under -icount shift=3,sleep=off in a fresh
# child process; run without pytest.
foreach target, info : pyqemu_import_tests
  if target in pyqemu_highlevel_cpus
    test('pyqemu-vclock-' + target, python,
         args: [files('test_vclock.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 300)
  endif
endforeach
# M1 shared RAM without a link (D60, D70): SharedMemory/SharedWindow,
# migrate and savevm refused, -only-migratable, the explicit flush_code
# of code in shared RAM (stale until flushed), two refused flushes in
# one peripheral callback, the MachineIR shared_memory lowering.  No
# protobuf needed; the linked scenario is pyqemu-shared-ram-linked.
foreach target, info : pyqemu_import_tests
  if target in pyqemu_highlevel_cpus
    test('pyqemu-shared-ram-' + target, python,
         args: [files('test_shared_ram.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module'], '--group', 'standalone'],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 300)
  endif
endforeach
# Clock-synchronized (lockstep) mode (U47, D5): pyqemu.sync.SyncPolicy,
# the lockstep launch of Machine.spawn, the peer time adapter and the
# coordinator time master over the U216 hook (T1-T8 of
# virtual-clock-hook.md section 8), with spawned and hand-built
# pyqemu-board peers; run without pytest.  Needs the extension, protoc
# for the schema and the protobuf runtime: without the runtime it runs
# the policy checks only and exits 77 (skip), as pyqemu-link does.
if pyqemu_protoc.found()
  foreach target, info : pyqemu_import_tests
    if target in pyqemu_highlevel_cpus
      test('pyqemu-lockstep-' + target, python,
           args: [files('test_lockstep.py'),
                  '--pkgdir', meson.project_build_root() / 'pyqemu',
                  '--gendir', meson.project_build_root(),
                  '--module', info['module']],
           depends: [info['ext'], pyqemu_link_schema],
           env: pyqemu_test_env,
           suite: 'pyqemu',
           timeout: 600)
      # Performance mode (U46, D5): no barrier, per-instance pacing
      # (host clock, fixed and adaptive icount), the advisory CLOCK
      # heartbeat, skew WARNINGs, advisory link DOWN, measured pace
      # and the RTC policy, with stub and spawned pyqemu-board peers;
      # same prerequisites and skip as pyqemu-lockstep.
      test('pyqemu-performance-' + target, python,
           args: [files('test_performance.py'),
                  '--pkgdir', meson.project_build_root() / 'pyqemu',
                  '--gendir', meson.project_build_root(),
                  '--module', info['module']],
           depends: [info['ext'], pyqemu_link_schema],
           env: pyqemu_test_env,
           suite: 'pyqemu',
           timeout: 300)
      # The G3 link port of a Python peripheral (U217, D44): two
      # spawned pyqemu-board children, each with a Python peripheral
      # with IRQ outputs and link ports, exchange a register access and
      # an interrupt through the real link endpoint (the coordinator in
      # the test process); link DOWN; the LinkPort checks without QEMU.
      # Same prerequisites and skip as pyqemu-lockstep.
      test('pyqemu-link-port-' + target, python,
           args: [files('test_link_port.py'),
                  '--pkgdir', meson.project_build_root() / 'pyqemu',
                  '--gendir', meson.project_build_root(),
                  '--module', info['module']],
           depends: [info['ext'], pyqemu_link_schema],
           env: pyqemu_test_env,
           suite: 'pyqemu',
           timeout: 300)
      # M1 shared RAM over a link (D60, D70): two spawned pyqemu-board
      # children share a memfd of this process, A writes and B reads
      # after a link barrier, B's refused windows (Python and C), path=
      # NotImplementedError.  Same prerequisites and skip (exit 77) as
      # pyqemu-lockstep; the other scenarios are pyqemu-shared-ram.
      test('pyqemu-shared-ram-linked-' + target, python,
           args: [files('test_shared_ram.py'),
                  '--pkgdir', meson.project_build_root() / 'pyqemu',
                  '--gendir', meson.project_build_root(),
                  '--module', info['module'], '--group', 'linked'],
           depends: [info['ext'], pyqemu_link_schema],
           env: pyqemu_test_env,
           suite: 'pyqemu',
           timeout: 300)
      # D71, the default sync semantics: an IPCC-like doorbell with
      # event-mirrored state between two spawned children (level events
      # on gpio link ports; no guest access waits for the link).  Same
      # prerequisites and skip as pyqemu-lockstep.
      test('pyqemu-link-doorbell-' + target, python,
           args: [files('test_link_sync.py'),
                  '--pkgdir', meson.project_build_root() / 'pyqemu',
                  '--gendir', meson.project_build_root(),
                  '--module', info['module'], '-k', 'doorbell'],
           depends: [info['ext'], pyqemu_link_schema],
           env: pyqemu_test_env,
           suite: 'pyqemu',
           timeout: 300)
      # D71, the synchronous blocking proxy (LinkPort(sync=True)) for an
      # HSEM-like device with one owner: the sync slot on a local
      # machine (block/wake, cancellation, refusal, retirement), the
      # two-child handover through the owner, deadline and owner loss,
      # and the handover under icount lockstep.  Same prerequisites and
      # skip as pyqemu-lockstep.
      test('pyqemu-link-sync-' + target, python,
           args: [files('test_link_sync.py'),
                  '--pkgdir', meson.project_build_root() / 'pyqemu',
                  '--gendir', meson.project_build_root(),
                  '--module', info['module'], '-k', 'hsem'],
           depends: [info['ext'], pyqemu_link_schema],
           env: pyqemu_test_env,
           suite: 'pyqemu',
           timeout: 600)
      # The E3 x-pyqemu-link netdev in a spawned pyqemu child (U494, D92
      # Q8 T2): a guest-driven stm32mp1-eth NIC on an EthSegment with a
      # stub peer, the T2 chain to a U328 uplink whose host side is a
      # mock ARP/ICMP responder (and slirp, explicit, with a
      # qemu-system-<target> that has it), and the DK2 NIC's binding
      # (arm only; pinned SVD only).  Only with --enable-pyqemu-link;
      # same prerequisites
      # and skip as pyqemu-lockstep.  Never a tap, bridge or sudo.
      # arm-softmmu (U494) and aarch64-softmmu (U501) are both built and
      # run with the gate on; the other targets are not registered.
      if get_option('pyqemu_link') and \
         target in ['arm-softmmu', 'aarch64-softmmu']
        pyqemu_eth_child_args = [files('test_link_netdev_child.py'),
                                 '--pkgdir',
                                 meson.project_build_root() / 'pyqemu',
                                 '--gendir', meson.project_build_root(),
                                 '--module', info['module']]
        pyqemu_eth_child_deps = [info['ext'], pyqemu_link_schema]
        if target == 'arm-softmmu' and 'qemu-system-arm' in emulators
          pyqemu_eth_child_args += [
            '--binary', emulators['qemu-system-arm'].full_path()]
          pyqemu_eth_child_deps += [emulators['qemu-system-arm']]
        elif target == 'aarch64-softmmu' and \
             'qemu-system-aarch64' in emulators
          pyqemu_eth_child_args += [
            '--binary', emulators['qemu-system-aarch64'].full_path()]
          pyqemu_eth_child_deps += [emulators['qemu-system-aarch64']]
        endif
        test('pyqemu-link-netdev-child-' + target, python,
             args: pyqemu_eth_child_args,
             depends: pyqemu_eth_child_deps,
             env: pyqemu_test_env,
             suite: 'pyqemu',
             timeout: 300)
      endif
    endif
  endforeach
endif
if pyqemu_import_tests.keys().length() > 1
  foreach first, info : pyqemu_import_tests
    foreach second, other : pyqemu_import_tests
      if first != second
        test('pyqemu-one-target-' + first + '-' + second, python,
             args: [files('one_target.py'),
                    '--pkgdir', meson.project_build_root() / 'pyqemu',
                    '--first', info['module'],
                    '--first-target', info['name'],
                    '--second', other['module']],
             depends: [info['ext'], other['ext']],
             env: pyqemu_test_env,
             suite: 'pyqemu')
      endif
    endforeach
  endforeach
endif

# Subprocess isolation and QMP control (U34): stock qemu-system-arm
# machines driven by the pure-Python pyqemu coordinator, which never
# imports the extension, so it does not need have_pyqemu.  The script
# skips (77) without qemu.qmp or on a non-POSIX host.
if 'qemu-system-arm' in emulators
  test('pyqemu-subprocess-arm', python,
       args: [files('test_subprocess.py'),
              '--binary', emulators['qemu-system-arm'].full_path()],
       depends: emulators['qemu-system-arm'],
       suite: 'pyqemu',
       timeout: 180)
  # Two-machine isolation (U35): PIDs, fds, runstate, virtual clocks and
  # guest state of two such machines do not cross.
  test('pyqemu-isolation-arm', python,
       args: [files('test_isolation.py'),
              '--binary', emulators['qemu-system-arm'].full_path()],
       depends: emulators['qemu-system-arm'],
       suite: 'pyqemu',
       timeout: 120)
endif

# The local instance link (U37, D6 R2): two Python stub peers and the
# pyqemu.link coordinator over socketpair and loopback transports.  Pure
# Python, no extension and no emulator; needs protoc for the schema
# module.  The protobuf runtime (D33) is not installed by the test: it
# runs when the venv already has it (a system package, or "meson compile
# pyvenv_pyqemu_group", which may use PyPI) and exits 77 (skip)
# otherwise, so "make check" never fetches anything.
if pyqemu_protoc.found()
  test('pyqemu-link', python,
       args: [files('test_link.py'),
              '--gendir', meson.project_build_root()],
       depends: [pyqemu_link_schema],
       suite: 'pyqemu',
       timeout: 60)
  # The remote network link (U38): the same scenario over a Unix socket
  # and TCP with mutual TLS, Unix-socket and TLS authentication and
  # tokens, heartbeat (also with a blocked send), handshake and relay
  # deadlines, reconnect and relay backpressure.  Same prerequisites and
  # skip as pyqemu-link; the TLS cases also need the openssl command for
  # a throwaway test PKI and are skipped without it or when it fails.
  test('pyqemu-link-net', python,
       args: [files('test_link_net.py'),
              '--gendir', meson.project_build_root()],
       depends: [pyqemu_link_schema],
       suite: 'pyqemu',
       timeout: 120)
  # The first foreign-simulator bridge (U39): pyqemu.link.bridge in
  # front of a deterministic stub simulator, a PEER_FOREIGN peer of the
  # coordinator, driven by a Python peer; the frames on the bridge's
  # transport are recorded and checked, then error, refusal, heartbeat
  # and teardown paths, and the bridge in a child process.  No QEMU and
  # no external simulator; same prerequisites and skip as pyqemu-link.
  test('pyqemu-link-bridge', python,
       args: [files('test_link_bridge.py'),
              '--gendir', meson.project_build_root()],
       depends: [pyqemu_link_schema],
       suite: 'pyqemu',
       timeout: 60)
  # The coordinator UART bridge (U508, D95 C4 L-B; T4 of
  # cortex-m0-uart-link.md): pyqemu.link.serial.ChardevUartBridge between
  # two fake socket chardev servers and a real coordinator: the byte
  # stream both ways and over MAX_STREAM_CHUNK events, the 64 KiB write
  # buffer's drop-and-count on a stalled socket (the session stays up, the
  # other direction flows), the coordinator's own drops, DOWN on chardev
  # EOF with the partner RESET, bridge peer ids beside the children's,
  # fault injection and teardown.  No QEMU; same prerequisites and skip
  # as pyqemu-link.
  test('pyqemu-link-serial', python,
       args: [files('test_link_serial.py'),
              '--gendir', meson.project_build_root()],
       depends: [pyqemu_link_schema],
       suite: 'pyqemu',
       timeout: 60)
  # Fault injection (U40): pyqemu.link.faults.FaultTransport drops,
  # duplicates, reorders, delays or tampers with frames of the U37 stub
  # peers, or disconnects, over every transport; authentication and
  # handshake failures on the wire.  The log ends with a pass/fail table
  # of the fault cases and the behaviour observed.  Same prerequisites
  # and skip as pyqemu-link; the TLS cases also need openssl.
  test('pyqemu-link-fault', python,
       args: [files('test_link_fault.py'),
              '--gendir', meson.project_build_root()],
       depends: [pyqemu_link_schema],
       suite: 'pyqemu',
       timeout: 60)
  # The vSwitch, D47 stage 1 (U326): the L2 forwarding core
  # (pyqemu.link.switch) alone, then the coordinator's Ethernet segment
  # with stub peers' eth ports: learning and flooding, 802.1Q
  # pass-through, counters, backpressure drops, MAC flush at DOWN,
  # reconnect and RESET, host-time aging (no policy, performance mode),
  # and under lockstep the D-strict order at the barrier, the
  # one-quantum bound and virtual-time aging.  The core cases always
  # run; the link cases skip like pyqemu-link without the runtime.
  test('pyqemu-vswitch', python,
       args: [files('test_vswitch.py'),
              '--gendir', meson.project_build_root()],
       depends: [pyqemu_link_schema],
       suite: 'pyqemu',
       timeout: 60)
  # The vSwitch as a link peer (P1, U327): switch.SwitchPeer with three
  # eth ports linked to stub peers by Coordinator.connect; learning,
  # unicast/flood, the originator's vtime_ns on every copy (D48), V0
  # pass-through, counters, aging/rate on host time, failed copies and
  # teardown.  Same prerequisites and skip as pyqemu-link.
  test('pyqemu-vswitch-peer', python,
       args: [files('test_vswitch_peer.py'),
              '--gendir', meson.project_build_root()],
       depends: [pyqemu_link_schema],
       suite: 'pyqemu',
       timeout: 60)
  # The vSwitch host-network uplink (U328, D47): backend validation,
  # pyqemu.link.uplink.EthUplink over a fake child, EthSegment
  # .attach_uplink with stub peers (receipt and lockstep), and with a
  # qemu-system-arm child a slirp "user,restrict=on" uplink answering
  # ARP and a bridge whose helper is missing.  Never a tap, bridge or
  # vmnet, never sudo, no host network.  The validation and fake-child
  # cases always run; the others skip like pyqemu-link, the QEMU cases
  # also without qemu-system-arm or slirp.
  pyqemu_uplink_args = [files('test_vswitch_uplink.py'),
                        '--gendir', meson.project_build_root()]
  pyqemu_uplink_deps = [pyqemu_link_schema]
  if 'qemu-system-arm' in emulators
    pyqemu_uplink_args += ['--binary',
                           emulators['qemu-system-arm'].full_path()]
    pyqemu_uplink_deps += [emulators['qemu-system-arm']]
  endif
  test('pyqemu-vswitch-uplink', python,
       args: pyqemu_uplink_args,
       depends: pyqemu_uplink_deps,
       suite: 'pyqemu',
       timeout: 60)
  # CAN on the link (U426, D77 O2 stage B, O3): the 72-byte PORT_CAN
  # frame codec (golden frames shared with the C unit test), the
  # coordinator SocketCAN bridge over a fake socket, the CanSegment with
  # stub peers (receipt and lockstep), two child processes on one
  # segment, and a real vcan0 only if it exists (never created, never
  # sudo).  The codec and bridge cases always run; the others skip like
  # pyqemu-link without the runtime.
  test('pyqemu-can-link', python,
       args: [files('test_can_link.py'),
              '--gendir', meson.project_build_root()],
       depends: [pyqemu_link_schema],
       suite: 'pyqemu',
       timeout: 60)
  # The can-host-pyqemu-link object (U426) of a stock qemu-system-arm:
  # two objects on one can-bus between two CanSegments, frames both
  # ways while paused, O3 refusals in C, the migration blocker,
  # object-del and the bounded send queue.  Only with
  # --enable-pyqemu-link; same prerequisites and skip as pyqemu-link.
  if get_option('pyqemu_link') and 'qemu-system-arm' in emulators
    test('pyqemu-can-link-qemu-arm', python,
         args: [files('test_can_link_qemu.py'),
                '--binary', emulators['qemu-system-arm'].full_path(),
                '--gendir', meson.project_build_root()],
         depends: [pyqemu_link_schema, emulators['qemu-system-arm']],
         suite: 'pyqemu',
         timeout: 180)
  endif
  # The E3 eth endpoint (U329; D49, D51-D56): the x-pyqemu-link netdev
  # of a stock qemu-system-arm (no guest: a hub joins it to a stream
  # netdev served by the test) with the coordinator, a stub peer, an
  # Ethernet segment, token auth and a raw protobuf peer for the wire
  # rules.  Only with --enable-pyqemu-link; same prerequisites and skip
  # as pyqemu-link.
  if get_option('pyqemu_link') and 'qemu-system-arm' in emulators
    test('pyqemu-link-netdev-arm', python,
         args: [files('test_link_netdev.py'),
                '--binary', emulators['qemu-system-arm'].full_path(),
                '--gendir', meson.project_build_root()],
         depends: [pyqemu_link_schema, emulators['qemu-system-arm']],
         suite: 'pyqemu',
         timeout: 120)
  endif
endif

# The machine IR value types and error taxonomy (U262, U21): pyqemu.ir
# frozen dataclasses, immutable mappings and the typed errors.  Pure
# Python, no extension, no emulator and no protoc; the script puts the
# vendored qemu.qmp wheel on its path for the pyqemu package import.
test('pyqemu-ir', python,
     args: [files('test_ir.py')],
     suite: 'pyqemu',
     timeout: 30)

# The SVD/DTS resolve, hash and cache stage (U260, OC4): pyqemu.catalogue
# with synthetic inputs behind file:// URLs, temporary caches and stub
# cpp/dtc scripts.  Pure Python, no extension, no emulator, no network
# and no system dtc; PYQEMU_ONLINE_TEST=1 adds a fetch of the pinned
# STM32F405 SVD.
test('pyqemu-catalogue', python,
     args: [files('test_catalogue.py')],
     suite: 'pyqemu',
     timeout: 60)

# The CMSIS-SVD importer (U22): pyqemu.svd parsing, normalization into
# pyqemu.ir register blocks, typed errors and the cross-check, on the
# synthetic fixtures under data/svd.  Pure Python, no extension, no
# emulator, no protoc and no network; the pinned STM32F405 case runs
# only when PYQEMU_STM32F405_SVD names a local copy (D22) and is skipped
# otherwise.
test('pyqemu-svd', python,
     args: [files('test_svd.py')],
     suite: 'pyqemu',
     timeout: 60)

# The DTS/DTB importer (E5 W2(b); D19, D63, D73): pyqemu.dts's stdlib
# FDT reader and the partial MachineIR importer, with a synthetic DTB
# writer, alias mapper and SVD cross-check cases.  Pure Python, no
# extension, no emulator and no network; the system dtc is looked up
# with find_program(..., required: false) and the dtc-dependent compile
# case skips when it (or cpp) is absent (D73).
pyqemu_dtc = find_program('dtc', required: false)
pyqemu_dts_env = environment()
if pyqemu_dtc.found()
  pyqemu_dts_env.set('PYQEMU_DTC', pyqemu_dtc.full_path())
endif
test('pyqemu-dts', python,
     args: [files('test_dts.py')],
     env: pyqemu_dts_env,
     suite: 'pyqemu',
     timeout: 60)

# The pure-Python half of the IR construction test (U24): alias
# resolution, overrides, the validation pass and the plan, without the
# extension; the machine scenarios are skipped there (no --pkgdir) and
# run in pyqemu-construct-<target> above.
test('pyqemu-construct', python,
     args: [files('test_construct.py')],
     suite: 'pyqemu',
     timeout: 60)

# The pure-Python half of the STM32MP157C-DK2 machine file test (U368):
# the RCC peripheral and ready hook, and the machine IR and its prepare
# over a synthetic SVD, and over the pinned ST SVD when available.
test('pyqemu-stm32mp157c-dk2', python,
     args: [files('test_stm32mp157c_dk2.py')],
     suite: 'pyqemu',
     timeout: 60)

# The pure-Python half of the DK2 direct-boot variant test (U417): its
# IR and direct-boot plan, over the synthetic SVD and the pinned ST SVD
# when available.
test('pyqemu-stm32mp157c-direct', python,
     args: [files('test_stm32mp157c_direct.py')],
     suite: 'pyqemu',
     timeout: 60)

# Overrides, hook validation and Python register hooks (U23):
# pyqemu.overrides applying overrides with a merge report, explicit
# DTS/SVD source selection, hook validation and the pure-Python register
# hook dispatcher, on register maps generated from data/svd.  Pure
# Python, no extension, no emulator and no network.
test('pyqemu-overrides', python,
     args: [files('test_overrides.py')],
     suite: 'pyqemu',
     timeout: 60)

# The pyqemu CAN API (U425; D77 O12): the IR shapes (CanBusNode,
# CanHostSpec, LinkRef(can_bus=)), their validation, the can_buses
# overrides and can_overrides (pure Python); Machine.add_can_bus/
# add_can_host and two stm32mp1-fdcan on one can-bus in a child.  The
# host vcan0 case skips without vcan0 (never created by the test).
# Registered where the target builds the controller.
# The STM32MP157C-DK2 FDCAN wiring (O10, O11) in the same script: the
# DK2 IR, the controllers built (virtual acknowledge alone, GIC SPIs
# 19-22 read by a guest, a frame through the shared message RAM, the
# spawn override); skipped without the pinned SVD.
test('pyqemu-can', python,
     args: [files('test_can.py')],
     suite: 'pyqemu',
     timeout: 60)
foreach target, info : pyqemu_import_tests
  if target == 'arm-softmmu' and \
     config_target_mak[target].has_key('CONFIG_STM32MP1_FDCAN')
    test('pyqemu-can-' + target, python,
         args: [files('test_can.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 300)
  endif
endforeach

# The console transport (U443; D80 console option A): ChardevInfo and
# the DK2 IR with its console UART4 as stm32mp1-usart (U450, D83; pure
# Python); Machine.add_chardev (file, pty, Unix/TCP socket, log file)
# and a UART's TX, status bits and interrupt in a child, also for the
# STM32MP15 subtype (reset ISR, ID registers of a USARTx and a UARTx,
# PRESC, FIFO-mode TX);
# host bytes echoed by a guest through a Unix socket and a pty of a
# spawned machine; the DK2 console chardev on UART4 with its RXNE
# (polled) or RTOF (FIFO mode) interrupt on GIC SPI 52.  The DK2 cases
# skip without the pinned SVD.
test('pyqemu-console', python,
     args: [files('test_console.py')],
     suite: 'pyqemu',
     timeout: 60)
foreach target, info : pyqemu_import_tests
  if target == 'arm-softmmu' and \
     config_target_mak[target].has_key('CONFIG_STM32L4X5_USART')
    test('pyqemu-console-' + target, python,
         args: [files('test_console.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 300)
  endif
endforeach

# gdb endpoints and CPU clusters (D91, U490; U407, U498): the gdb=
# spellings, refusals and launcher default without QEMU; with the
# extension, add_cluster()/add_cpu(cluster=), and over the RSP client
# gdb_rsp.py a local 2-CPU machine, start stopped, breakpoints, all-stop
# and one-thread step, two instances, a Python peripheral's attrs.debug,
# Unix and chardev endpoints, failures, teardown, cluster inferiors, T11
# (a 2-CPU GICD read from the stub after U407's guard), GD8 (a static
# A32 marker program, Z0 on the marker and the magic register set over
# RSP), SpawnedMachine.start_gdb() and its refusals, and a CPU-less
# machine under PYQEMU_GDB (strict, gdb=False escapes).  The lockstep
# cases need the protobuf runtime (pyvenv_pyqemu_group) and the generated
# link schema (pyqemu-link-schema); without them they skip.
test('pyqemu-gdb', python,
     args: [files('test_gdb.py')],
     suite: 'pyqemu',
     timeout: 60)
foreach target, info : pyqemu_import_tests
  if target in pyqemu_highlevel_cpus
    gdb_depends = [info['ext']]
    if pyqemu_protoc.found()
      gdb_depends += [pyqemu_link_schema]
    endif
    test('pyqemu-gdb-' + target, python,
         args: [files('test_gdb.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--gendir', meson.project_build_root(),
                '--module', info['module']],
         depends: gdb_depends,
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 600)
  endif
endforeach

# Generated SD/eMMC boot media (U444; D81, D84, D86): pyqemu.media's GPT,
# layout validation, manifest key and reuse check and the ST
# FlashLayout rules of pyqemu.machines.stm32mp1_media over a synthetic
# TSV and tar.gz catalogue entry (and the pinned DK2 TSV when its members
# are in the user cache), and the DK2 IR with SDMMC1 (pure Python,
# temporary directories only); in children, the in-house image API
# (Machine.create_image/open_image over QEMU's block layer, no external
# tool), qcow2 generation (only clusters with data allocated), reuse and
# every regeneration trigger, overlays, Machine.add_drive and Drive I/O,
# an sd-card on stm32mp1-sdmmc read and written by CMD17/CMD24,
# persistence, the fresh-run overlay and the DK2's build(sdcard=...).
# The DK2 cases skip without the pinned SVD; PYQEMU_OSTL_TEST=1 adds the
# real DK2 SD card generated by a spawned build and read through SDMMC1.
test('pyqemu-media', python,
     args: [files('test_media.py')],
     suite: 'pyqemu',
     timeout: 60)
foreach target, info : pyqemu_import_tests
  if target == 'arm-softmmu' and \
     config_target_mak[target].has_key('CONFIG_STM32_SDMMC')
    test('pyqemu-media-' + target, python,
         args: [files('test_media.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 300)
  endif
endforeach

# The D79 SoC/board/script layering and the unified firmware-loading
# API (U446): the DK2 board IR as the STM32MP157 SoC constructor with
# the board's choices, the SoC's board parameters, FirmwareLoad, the
# board argument checks and the media target over an in-memory GPT card
# (pure Python); in children, over the pinned SVD, the full boot through
# the board (raw and ELF images into the secure view's boot ROM, reset
# reload, a raw image into an SD-card GPT partition read through
# SDMMC1, the console chardev, load errors), the direct boot through the
# board API with a full-mode load over its initrd, a failing firmware=
# load, the sdcard generate branch over a synthetic generator, and
# build(firmware=..., sdcard=...) of a spawned child, the mask-ROM
# target (U460: MaskRomTarget refusals and Loaded in pure Python, a
# synthetic STM32 image handed over through the DK2's 'rom' target with
# its SD BOOT_CONTEXT; skipped without the ROM stub); plus the prepared
# DK2 IR against digests of the pre-U446 single-file module.
test('pyqemu-board-firmware', python,
     args: [files('test_board_firmware.py')],
     suite: 'pyqemu',
     timeout: 60)
foreach target, info : pyqemu_import_tests
  if target == 'arm-softmmu' and \
     config_target_mak[target].has_key('CONFIG_STM32_SDMMC')
    test('pyqemu-board-firmware-' + target, python,
         args: [files('test_board_firmware.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: have_stm32mp1_rom_stub ?
                  [info['ext'], pyqemu_stm32mp1_rom_stub] : [info['ext']],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 300)
  endif
endforeach

# The STM32MP1 TrustZone gates (U371, U361): the TZC-400 (hw/misc/
# tzc400.c) filtering a DDR by world and NSAID with its faults (DECERR,
# tzcint, FAIL_* registers, overrun, overlap) and a guest whose TLB sees
# a reconfiguration; the ETZPC (hw/misc/stm32mp1_etzpc.c) driving
# pyqemu-attrs-gate deny lines, re-driven after a system reset.  One
# machine in a fresh child process.  AArch32 only (an A15 with EL3).
# Registered only where the target's Kconfig selects both devices
# (not with --without-default-devices unless a board selects them).
foreach target, info : pyqemu_import_tests
  if target == 'arm-softmmu' and \
     config_target_mak[target].has_key('CONFIG_TZC400') and \
     config_target_mak[target].has_key('CONFIG_STM32MP1_ETZPC')
    test('pyqemu-tz-gates-' + target, python,
         args: [files('test_tz_gates.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 180)
  endif
endforeach

# The STM32MP157C-DK2 secure map (U380, U383, G11): the ROM secure-only
# for good; SYSRAM behind the ETZPC TZMA1 port; every peripheral and
# memory with a DECPROT index behind a pyqemu-attrs-gate firewall on its
# ETZPC DECPROT lines; opened and closed by secure ETZPC writes (USART2,
# non-secure at reset, closed and reopened), back to the reset DECPROT
# values after a system reset (U361); a guest running from behind a TZMA
# port.  The pure-Python IR checks always run; each machine runs in a
# fresh child process; the pinned ST SVD variants are skipped when the
# SVD is not available locally.
foreach target, info : pyqemu_import_tests
  if target == 'arm-softmmu' and \
     config_target_mak[target].has_key('CONFIG_STM32MP1_ETZPC')
    test('pyqemu-stm32mp157c-secure-' + target, python,
         args: [files('test_stm32mp157c_secure.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 300)
  endif
endforeach

# The STM32MP1 mask-ROM stub and CPU1 bring-up handoff (E11 W4, U374;
# D74 2(a'), G2): the A32 stub blob's instruction shapes, the STM32 v1
# header parser and checksum, the BootAPIContext layout, the handoff
# range checks, and a DK2 machine over the synthetic SVD where the stub
# at address 0 boots CPU0, handles SGI 0 and wrong-magic SGI 8, wakes
# CPU1 with TAMP BKP4/BKP5 and SGI 8 and checks the GICC_IAR/EOIR path
# (the second SGI is delivered only after the first EOI).  The pure
# Python tests run unconditionally; the machine test runs for the arm
# extension.  Without llvm-mc and llvm-objcopy the blob checks skip.
pyqemu_stm32mp1_boot_args = [files('test_stm32mp1_boot.py')]
pyqemu_stm32mp1_boot_deps = []
if have_stm32mp1_rom_stub
  pyqemu_stm32mp1_boot_args += [
    '--stub', meson.project_build_root() / 'pyqemu' / 'machines' /
              'stm32mp1_rom_stub.bin']
  pyqemu_stm32mp1_boot_deps += [pyqemu_stm32mp1_rom_stub]
endif
test('pyqemu-stm32mp1-boot', python,
     args: pyqemu_stm32mp1_boot_args,
     depends: pyqemu_stm32mp1_boot_deps,
     suite: 'pyqemu',
     timeout: 60)
foreach target, info : pyqemu_import_tests
  if target == 'arm-softmmu'
    test('pyqemu-stm32mp1-boot-' + target, python,
         args: pyqemu_stm32mp1_boot_args + [
           '--pkgdir', meson.project_build_root() / 'pyqemu',
           '--module', info['module']],
         depends: pyqemu_stm32mp1_boot_deps + [info['ext']],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 300)
  endif
endforeach

# The Cortex-M0 demo board and its UART firmware (qemu:D95 C1-C3, U506):
# T1, the vector table of the pyqemu-m0-uart-demo image, and the board
# IR, pure Python; with the extension, the armv7m node's CPU adopted and
# reset from the flash, and T2, a spawned board running the demo's line
# protocol over its socket chardev; with qemu-system-arm, T3, the same
# firmware and protocol on the stock microbit machine.  Without llvm-mc
# and llvm-objcopy the firmware tests skip.
pyqemu_m0_uart_args = [files('test_m0_uart.py')]
pyqemu_m0_uart_deps = []
if have_m0_uart_demo
  pyqemu_m0_uart_args += [
    '--firmware', meson.project_build_root() / 'pyqemu' / 'machines' /
                  'cortex_m0_uart_demo.bin']
  pyqemu_m0_uart_deps += [pyqemu_m0_uart_demo]
endif
test('pyqemu-m0-uart', python,
     args: pyqemu_m0_uart_args,
     depends: pyqemu_m0_uart_deps,
     suite: 'pyqemu',
     timeout: 30)
foreach target, info : pyqemu_import_tests
  if target == 'arm-softmmu' and \
     config_target_mak[target].has_key('CONFIG_NRF51_SOC')
    pyqemu_m0_uart_qemu = []
    pyqemu_m0_uart_qemu_deps = []
    if 'qemu-system-arm' in emulators
      pyqemu_m0_uart_qemu = [
        '--qemu', emulators['qemu-system-arm'].full_path()]
      pyqemu_m0_uart_qemu_deps = [emulators['qemu-system-arm']]
    endif
    test('pyqemu-m0-uart-' + target, python,
         args: pyqemu_m0_uart_args + pyqemu_m0_uart_qemu + [
           '--pkgdir', meson.project_build_root() / 'pyqemu',
           '--module', info['module']],
         depends: pyqemu_m0_uart_deps + pyqemu_m0_uart_qemu_deps +
                  [info['ext']],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 120)
  endif
endforeach

# The STM32MP157C-DK2 full boot of the pinned OpenSTLinux SD chain, stage
# S1 (U375/U460; D87): a spawned DK2 with the generated SD card and the
# pinned TF-A BL2 handed over through the board's mask-ROM target, its
# console showing BL2's Model line (S1) and, under -icount (U469, a
# test-only timebase), BL2 booting BL32 and OP-TEE's early console
# (S3), then OP-TEE's handoff and U-Boot's banner and DRAM line (S4,
# U472; -icount shift=4).  Opt-in: it skips (77) unless
# PYQEMU_OSTL_TEST=1, the pinned SVD and OpenSTLinux members are in the
# user cache and the ROM stub is built.
if have_stm32mp1_rom_stub
  foreach target, info : pyqemu_import_tests
    if target == 'arm-softmmu' and \
       config_target_mak[target].has_key('CONFIG_STM32_SDMMC')
      test('pyqemu-stm32mp1-ostl-boot-' + target, python,
           args: [files('test_stm32mp1_ostl_boot.py'),
                  '--pkgdir', meson.project_build_root() / 'pyqemu',
                  '--module', info['module']],
           depends: [info['ext'], pyqemu_stm32mp1_rom_stub],
           env: pyqemu_test_env,
           suite: 'pyqemu',
           timeout: 1200)
      # The network stage (D92 A3, qemu:U493): the same boot with the
      # NIC on a mock peer (PYQEMU_ETH_TEST=mock, unprivileged) or the
      # pre-created T1 tap (=tap, manual), a U-Boot ping and the guest
      # snippet to the Linux markers.  Opt-in: it skips (77) unless
      # PYQEMU_OSTL_TEST=1 and PYQEMU_ETH_TEST are set; the Linux login
      # takes about half an hour of host time on a non-sanitizer build.
      test('pyqemu-stm32mp1-ostl-eth-' + target, python,
           args: [files('test_stm32mp1_ostl_boot.py'),
                  '--pkgdir', meson.project_build_root() / 'pyqemu',
                  '--module', info['module'], '--eth-stage'],
           depends: [info['ext'], pyqemu_stm32mp1_rom_stub],
           env: pyqemu_test_env,
           suite: 'pyqemu',
           timeout: 3600)
    endif
  endforeach
endif

# The DK2 network stage's helpers (D92 A3, qemu:U493): the
# PYQEMU_ETH_TEST selection, the T1 tap check, the guest snippet and
# markers, and the mock peer's ARP/ICMP/UDP echo over a Unix stream
# socket.  Pure Python, no extension, no emulator and no privilege.
test('pyqemu-stm32mp1-eth-mock', python,
     args: [files('test_stm32mp1_eth_mock.py')],
     suite: 'pyqemu',
     timeout: 30)

# The STM32MP15x BSEC, HSEM, IPCC, RNG, RTC and TAMP Python peripherals
# (E11 W4, U373): the models' registers, reset, IRQs and events in pure
# Python, and the DK2 machine IR's Python nodes and GIC links over the
# synthetic SVD (and the pinned ST SVD when available).
test('pyqemu-stm32mp1-peripherals', python,
     args: [files('test_stm32mp1_peripherals.py')],
     suite: 'pyqemu',
     timeout: 60)
# The same with the extension: the models in the DK2 machine built in a
# child process.  The HSEM one-owner synchronous path (D71) in two
# spawned children over the link is its own test, defined with protoc
# (the schema) and skipped (77) without the protobuf runtime, as
# pyqemu-link-sync is; "meson compile pyvenv_pyqemu_group" installs the
# runtime (D33, may use PyPI), so a CI job that wants it to run builds
# that target before "meson test".
foreach target, info : pyqemu_import_tests
  if target == 'arm-softmmu'
    test('pyqemu-stm32mp1-peripherals-' + target, python,
         args: [files('test_stm32mp1_peripherals.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module'], '-x', 'hsem_sync_path'],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 600)
    if pyqemu_protoc.found()
      test('pyqemu-stm32mp1-hsem-sync-' + target, python,
           args: [files('test_stm32mp1_peripherals.py'),
                  '--pkgdir', meson.project_build_root() / 'pyqemu',
                  '--gendir', meson.project_build_root(),
                  '--module', info['module'], '-k', 'hsem_sync_path'],
           depends: [info['ext'], pyqemu_link_schema],
           env: pyqemu_test_env,
           suite: 'pyqemu',
           timeout: 300)
    endif
  endif
endforeach

# The virtual-clock timer of Python peripherals (U386): the handle's
# timer API in pure Python, and the pyqemu-peripheral's QEMU_CLOCK_VIRTUAL
# timer in a local machine with an idle guest (expiry callback, IRQ
# commit, re-arm, raising callback, reset cancel, destroyed and timerless
# peripherals), once with TCG's clock and once under icount; one child
# process each.
foreach target, info : pyqemu_import_tests
  if target in pyqemu_highlevel_cpus
    test('pyqemu-peripheral-timer-' + target, python,
         args: [files('test_peripheral_timer.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 300)
  endif
endforeach

# Guest-initiated machine reset from a Python peripheral (U472, D88):
# the handle's request API in pure Python, and its commit
# (qemu_system_reset_request, guest cause) from a guest write to a
# generic peripheral and to the STM32MP1 RCC's RCC_MP_GRSTCSETR in a
# local machine; one child process each.
foreach target, info : pyqemu_import_tests
  if target in pyqemu_highlevel_cpus
    test('pyqemu-peripheral-reset-' + target, python,
         args: [files('test_peripheral_reset.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 300)
  endif
endforeach

# The qdev clocks of Python peripherals (U393): a peripheral's clock
# output driving another's clock input (clock_changed() as a callback
# inside the propagation, its timer committed), a machine clock driving
# an input, the refresh before realize/reset, the refusals of
# add_peripheral and a raising clock_changed(); in a child process.
foreach target, info : pyqemu_import_tests
  if target in pyqemu_highlevel_cpus
    test('pyqemu-peripheral-clock-' + target, python,
         args: [files('test_peripheral_clock.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 300)
  endif
endforeach

# The launcher CLI (U445, D82): pyqemu.cli invoked as "python -m pyqemu
# [--build DIR] [--target TARGET] <target.py> [args...]".  The pure-Python
# test uses a fake build tree and a fake qemu._qemu_<target> module; the
# per-target test runs a target script through the build pyvenv and the
# real extension, builds and closes a pyqemu-board with Machine.local
# (build and target auto-detected) and checks for sanitizer reports.
test('pyqemu-cli', python,
     args: [files('test_cli.py')],
     suite: 'pyqemu',
     timeout: 60)
foreach target, info : pyqemu_import_tests
  if target in pyqemu_highlevel_cpus
    test('pyqemu-cli-' + target, python,
         args: [files('test_cli.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module']],
         depends: info['ext'],
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 180)
  endif
endforeach

# T5 of the Cortex-M0 UART link (qemu:D95 C5/C8, U507): a spawned M0
# demo board (the pyqemu-m0-uart-demo firmware, the protocol server) and
# a spawned STM32MP157C-DK2 direct-booting the pyqemu-m0uart-blob client
# on its UART7 (uarts=), until "T5-PASS" on the DK2 console, in < 90 s,
# twice: linked by the coordinator and two ChardevUartBridge peers (the
# D95 C4 L-B link, U508; needs the link schema, built here when protoc
# is found, and the protobuf runtime, else that case alone skips) and by
# a test-local socket pump (the L-A fallback).  Skips (77) without
# llvm-mc/llvm-objcopy or without the pinned ST SVD in the default user
# cache (the synthetic SVD has no USART4/USART7).
pyqemu_m0uart_deps = [pyqemu_m0_uart_demo, pyqemu_m0uart_blob]
pyqemu_m0uart_link_args = []
if pyqemu_protoc.found()
  # without protoc the coordinator case gets no --gendir and skips
  pyqemu_m0uart_deps += [pyqemu_link_schema]
  pyqemu_m0uart_link_args = ['--gendir', meson.project_build_root()]
endif
foreach target, info : pyqemu_import_tests
  if target == 'arm-softmmu' and have_m0_uart_demo and have_m0uart_blob
    test('pyqemu-stm32mp157c-m0uart-' + target, python,
         args: [files('test_stm32mp157c_m0uart.py'),
                '--pkgdir', meson.project_build_root() / 'pyqemu',
                '--module', info['module'],
                '--firmware', meson.project_build_root() / 'pyqemu' /
                              'machines' / 'cortex_m0_uart_demo.bin',
                '--blob', meson.project_build_root() / 'pyqemu' /
                          'machines' / 'stm32mp1_m0uart_blob.bin'] +
               pyqemu_m0uart_link_args,
         depends: [info['ext']] + pyqemu_m0uart_deps,
         env: pyqemu_test_env,
         suite: 'pyqemu',
         timeout: 120)
  endif
endforeach
