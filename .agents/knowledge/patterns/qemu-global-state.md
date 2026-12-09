# QEMU mutable global state on the machine path

Store: `qemu:U31` · Epic: E7 · Feeds: D1, U11, U33, U34, U75 · Tree: `pyqemu` @ dfd84c5b80

## When to use

Use this note before any of these:

- designing the binding module boundary (U11, D17);
- splitting libraries (U33);
- designing subprocess isolation or IPC (U34);
- writing the two-machine test (U35);
- proposing in-process multi-machine work (U75).

It names every process-global on the path qemu_init → `-M` → realize →
main loop. It also says which library holds each one and what isolation
each one forces.

## Method

- Structural sweep with ast-grep over the machine-path directories. It
  used two rules:
  - file-scope or `static` declarations that are not `const`, not
    `extern` and not functions;
  - `const T *` declarations, where the pointer itself is still mutable.
- A `rg` sweep for TLS macros (`QEMU_DEFINE_*CO_TLS`) and
  `__constructor__` registrations.
- The definitions on the init path were then read by hand:
  - `system/vl.c:2868` qemu_init;
  - `system/runstate.c:1104` qemu_init_subsystems;
  - qemu_create_machine, qmp_x_exit_preconfig, qemu_cleanup.
- Each file was mapped to its library from the meson.build source sets.
- Evidence marks: **O** means a file was read or a command was run.
  **I** means inferred.
- Isolation codes:
  - **SH**: shareable across instances (code or read-mostly data);
  - **PM**: per-machine in-process is possible after factoring;
  - **SP**: subprocess-only today, or an OS-process resource.
- Library codes:
  - **TI**: target-independent (libqom, libqemuutil, libhwcore,
    libsystem, common_all, libmigration, libblock, libblockdev, libqmp,
    libchardev, libui, libauthz, libcrypto, libio, libaudio);
  - **PT**: per-target (libqemu-<target>, system_<arch>, common_<arch>,
    stubs_<arch>, specific_ss).

Library facts (all O):

- TCG and accel/tcg are in libsystem: `tcg/meson.build:31`,
  `accel/tcg/meson.build:23`.
- `system/*.c` is in libsystem: `system/meson.build:1-28`.
- The hw/core split:
  - qdev, bus, resettable, irq, clock → libhwcore
    (`hw/core/meson.build:2-14`);
  - machine, sysbus, reset, loader, numa → libsystem (`:29-45`).
- `cpu-common.c` and `page-vary-common.c` are in common_all:
  `meson.build:3902,3926`.
- `os-posix.c` is in libblockdev: `meson.build:3897`.
- libqemuutil includes `stub_ss`: `meson.build:3854`.
- accel/kvm is in specific_ss, so it is per-target:
  `accel/kvm/meson.build:7`.
- The arm translator and boards are in system_arm:
  `target/arm/meson.build:78`, `hw/arm/meson.build`.

## Headline findings

1. Almost every blocking global lives in a TI library, not in a
   per-target one.
   - Examples: the QOM table, machine phase, memory, BQL, CPU list,
     TCG context, main loop and runstate.
   - So D17 option C (a shared TI core) shares those singletons.
   - That gives code dedup, not multiple machines.
2. A second qemu_init or a second machine in one copy of the globals
   aborts. It does not merely misbehave (all O by reading):
   - `phase_advance` asserts monotonic order: `hw/core/qdev.c:875-878`;
   - adding a second `machine` child to the root hits `error_abort`:
     `qom/object.c:1374,1405`;
   - `object_set_machine_compat_props` asserts it runs once:
     `qom/compat-properties.c:52-55`;
   - `migration_object_init` asserts it runs once:
     `migration/migration.c:311-319`;
   - `qemu_set_current_aio_context` asserts the thread has none yet:
     `util/async.c:741`;
   - `cpu_common_parse_features` asserts it runs once:
     `hw/core/cpu-common.c:183-184`.
3. Two different per-target modules in one process collide even with
   private copies of the globals. They share process-wide resources:
   - the glib default GMainContext (`util/main-loop.c:213-219,292,499`);
   - the g_log default handler and prgname (`util/error-report.c:438-445`);
   - signal dispositions and the signal mask (`os-posix.c:43-67`,
     `util/main-loop.c:100-125`, `system/cpus.c:344-355`);
   - atexit and pthread_atfork handlers (`system/runstate.c:1116`,
     `util/rcu.c:488-495`);
   - rlimits, prctl settings and terminal state.
   - Over a shared core they also hit the "more than one target-info"
     fatal error (`target-info-qom.c:43-55`).
   - They also hit the one-shot TCG initialize
     (`accel/tcg/cpu-exec.c:1065-1078`).
4. The current tree already holds the pieces upstream uses for
   multi-target linking:
   - `multi_target_supported_targets` at `meson.build:4357-4360,4653-4659`;
   - `tests/unit/test-multi-target.c:36-51`, where each target's QOM
     init runs in a subprocess.
   - So linking several targets into one image is supported upstream;
     running two targets in one process is not.
5. Loading the extension already starts state and threads:
   - the `call_rcu` thread starts from a constructor, and pthread_atfork
     handlers are registered (`util/rcu.c:425-441,488-495`);
   - `__attribute__((constructor))` fills the module, QMP and trace
     lists (`include/qemu/module.h:28-40`, `monitor/qmp-cmds.c:194`).
   - So the parent Python process must not import the extension if it
     will fork children (I).

## Grouped inventory

Column order: Symbol | file:line | lifetime | mut | factor | iso |
lib | ev

### A. QOM and module init

| Symbol | file:line | lifetime | mut | factor | iso | lib | ev |
|---|---|---|---|---|---|---|---|
| type_table | qom/object.c:85 (init :3242) | proc-once | Y | partial | SP | TI libqom | O |
| type_interface | qom/object.c:83 | proc-once | Y | partial | SP | TI libqom | O |
| enumerating_types | qom/object.c:87 | proc | Y | yes | SH* | TI libqom | O |
| duplicate type → abort() | qom/object.c:107-110 | — | — | — | SP | TI | O |
| root (static local) | qom/object.c:1849 | proc-once | Y | yes | SP | TI libqom | O |
| internal_root | qom/object.c:1865 | proc-once | Y | yes | SP | TI libqom | O |
| ObjectClass instances (ti->class) | qom/object.c:363 | proc | after class_init | no | SH (I) | TI+PT | O/I |
| object_/class_cast_cache | qom/object.c:1013-1034,1104-1126 | proc | atomic | n/a | SH | TI | O |
| object_compat_props[3] | qom/compat-properties.c:26 | mach | Y | yes | PM | TI libqom | O |
| init_type_list[], modules_init_done[] | util/module.c:39-40 | proc-once | Y | partial | SP | TI libqemuutil | O |
| dso_init_list, inited | util/module.c:42,46 | proc | Y | no | SP | TI | O |
| module_info, module_arch | util/module.c:120-121 | proc | Y | yes | SP | TI | O |
| loaded_modules, module_loaded_qom_all | util/module.c:213,317 | proc | Y | no | SP | TI | O |
| target_info_ptr | target-info-qom.c:37 (set :43-59) | proc-once | Y | partial | SP | TI libsystem | O |
| target_page | page-vary-common.c:28 (final :53-66) | proc-once | Y | no | SP | TI common_all, PT value | O |

\* `enumerating_types` is safe to share only under the BQL.

### B. Machine construction, qdev, reset

| Symbol | file:line | lifetime | mut | factor | iso | lib | ev |
|---|---|---|---|---|---|---|---|
| current_machine | hw/core/machine.c:238 | mach | Y | yes | PM | TI libsystem | O |
| machine_init_done_notifiers | hw/core/machine.c:1709 | mach | Y | yes | PM | TI | O |
| hw_compat_* arrays | hw/core/machine.c:44-222 | proc | declared mutable, used RO | n/a | SH (I) | TI | O |
| machine_phase | hw/core/qdev.c:868 | mach | Y | yes | PM | TI libhwcore | O |
| qdev_get_machine static cache | hw/core/qdev.c:843 | proc-once | Y | yes | SP | TI | O |
| unattached_count | hw/core/qdev.c:267 | mach | Y | yes | PM | TI | O |
| qdev_hot_added/removed | hw/core/qdev.c:44-45 | mach | Y | yes | PM | TI | O |
| device_listeners | hw/core/qdev.c:162 | proc | Y | yes | PM | TI | O |
| global_props gp | hw/core/qdev-properties.c:983 | mach | Y | yes | PM | TI libhwcore | O |
| main_system_bus | hw/core/sysbus.c:313 | proc-once | Y | yes | SP | TI libsystem | O |
| root_reset_container | hw/core/reset.c:37 | proc-once | Y | yes | SP | TI | O |
| enter/exit_phase_in_progress | hw/core/resettable.c:39-40 | proc | Y | partial | PM | TI | O |
| roms, fw_cfg, roms_loaded | hw/core/loader.c:76,993-994 | mach | Y | yes | PM | TI | O |
| have_memdevs, have_mem, max_numa_nodeid | hw/core/numa.c:52-59 | mach | Y | yes | PM | TI | O |
| cpu_globals_initialized | hw/core/cpu-common.c:178 | proc-once | Y | yes | SP | TI | O |
| qdev_get_peripheral(_anon) caches | system/qdev-monitor.c:352,363 | proc-once | Y | yes | SP | TI | O |
| anon_count | system/qdev-monitor.c:622 | mach | Y | yes | PM | TI | O |
| fw_boot_order, boot_set_handler, fw_lchs, bootcount | system/bootdevice.c:44-47,105,361 | mach | Y | yes | PM | TI | O |

### C. CLI and options (machine selection)

| Symbol | file:line | lifetime | mut | factor | iso | lib | ev |
|---|---|---|---|---|---|---|---|
| vm_config_groups[48], drive_config_groups[5] | util/qemu-config.c:10-11 | proc | Y | yes | SP | TI | O |
| qemu_add_opts aborts when full | util/qemu-config.c:77-91 | — | — | — | SP | TI | O |
| vl.c option statics | system/vl.c:169-207 | proc | Y | yes | PM | TI libsystem | O |
| QemuOptsList statics (heads hold parsed opts) | system/vl.c:235-777; hw/core/numa.c:45; system/qdev-monitor.c:1160,1174; chardev/char.c:923 | proc | Y | partial | PM | TI | O |
| device_configs | system/vl.c:1296 | proc | Y | yes | PM | TI | O |
| parallel index | system/vl.c:1495 | proc | Y | yes | PM | TI | O |
| system/globals.c set | system/globals.c:44-77 | proc | Y | yes | PM | TI | O |
| reboot/shutdown/panic_action | system/runstate-action.c:16-18 | mach | Y | yes | PM | TI | O |
| rtc_base_type, rtc offsets, rtc_clock | system/rtc.c:38-47 | mach | Y | yes | PM | TI | O |
| compat_policy | qapi/qapi-util.c:21 | proc | Y | yes | PM | TI | O |

Notes on the rows above:

- The vl.c option statics include machine_opts_dict, object_opts,
  device_opts, serial_hds (:191), cpu_option, accelerators, mem_path,
  incoming and the default_* flags.
- system/globals.c holds autostart, vga_*, graphic_*, qemu_name,
  qemu_uuid, option_rom, parallel_hds and xen_*.
- Re-running qemu_init would call `qemu_add_opts` 28 more times
  (`system/vl.c:2876-2909`), past the 47 usable slots (I, by counting).

### D. Memory and address spaces

| Symbol | file:line | lifetime | mut | factor | iso | lib | ev |
|---|---|---|---|---|---|---|---|
| system_memory, system_io | system/physmem.c:98-99 (init :3109) | proc-once | Y | partial | SP | TI libsystem | O |
| address_space_memory/_io | system/physmem.c:101-102 | proc-once | Y | partial | SP | TI | O |
| io_mem_unassigned | system/physmem.c:104 | proc | Y | yes | SH (I) | TI | O |
| ram_list | system/physmem.c:96 | proc | Y | partial | SP | TI | O |
| ram_block_discard_* counters/mutex | system/physmem.c:4393-4400 | proc | Y | yes | PM | TI | O |
| machine_memory_init (once) | system/physmem.c:3647-3660 | proc-once | — | — | SP | TI | O |
| memory_region_transaction_depth, *_pending | system/memory.c:44-46 | proc | Y | partial | SP | TI | O |
| global_dirty_tracking | system/memory.c:47 | proc | Y | yes | PM | TI | O |
| memory_listeners, address_spaces, flat_views, empty_view | system/memory.c:49-55,1045 | proc | Y | partial | SP | TI | O |

### E. CPUs, BQL, accel, TCG

| Symbol | file:line | lifetime | mut | factor | iso | lib | ev |
|---|---|---|---|---|---|---|---|
| qemu_cpu_list_lock, exclusive conds, pending_cpus | cpu-common.c:27-35 | proc | Y | partial | SP | TI common_all | O |
| cpus_queue (CPU_FOREACH/first_cpu) | cpu-common.c:73 | proc | Y | partial | SP | TI | O |
| cpu_list_generation_id, cpu_index_auto_assigned | cpu-common.c:74,83 | proc | Y | yes | SP | TI | O |
| current_cpu | cpu-common.c:124 | thread | Y | n/a | SH | TI | O |
| bql | system/cpus.c:65 | proc | Y | partial | SP | TI libsystem | O |
| bql_locked (TLS) | system/cpus.c:468 | thread | Y | n/a | SP | TI | O |
| cpus_accel | system/cpus.c:70 | proc | Y | yes | SP | TI | O |
| io_thread, qemu_cpu_cond, qemu_pause_cond | system/cpus.c:363-368 | proc | Y | partial | SP | TI | O |
| current_accel() → current_machine | accel/accel-system.c:57-60 | mach | — | yes | PM | TI | O |
| tcg_init_ctx, tcg_ctx (TLS), tcg_ctxs, tcg_cur/max_ctxs, tcg_env, tcg_splitwx_diff | tcg/tcg.c:239-247 | proc-once | Y | no | SP | TI libsystem | O |
| tcg_target_available_regs, all_cts | tcg/tcg.c:253-254,3225 | proc-once | Y | n/a | SH | TI | O |
| region, region_trees, static_code_gen_buffer | tcg/region.c:77-85,508 | proc | Y | no | SP | TI | O |
| tb_ctx | accel/tcg/translate-all.c:41 | proc | Y | partial | SP | TI | O |
| tb_root, l1_map, v_l1_* | accel/tcg/tb-maint.c:91,176-188 | proc | Y | partial | SP | TI | O |
| tcg_target_initialized (one-shot) | accel/tcg/cpu-exec.c:1065 | proc-once | Y | partial | SP | TI | O |
| use_icount, icount_sleep, icount_align_option | accel/tcg/icount-common.c:47-54 | proc | Y | yes | SP | TI | O |
| tcg_allowed, one_insn_per_tb | accel/tcg/cpu-exec-common.c:29; tcg-all.c:86 | proc | Y | yes | SP | TI | O |
| rr_kick_vcpu_timer, rr_current_cpu, single_tcg_* | accel/tcg/tcg-accel-ops-rr.c:63-64,321-322 | proc | Y | partial | SP | TI | O |
| TCGv globals cpu_R, cpu_NF..., cpu_exclusive_* | target/arm/tcg/translate.c:51-54 | proc-once | Y | no | SP | PT system_arm | O |
| cpu_X, cpu_pc, cpu_gcspr, cpu_exclusive_high | target/arm/tcg/translate-a64.c:33-38 | proc-once | Y | no | SP | PT | O |
| supported_event_map | target/arm/cpregs-pmu.c:180 | proc | Y | n/a | SH (I) | PT | O |
| kvm_state, kvm_* flags, lists | accel/kvm/kvm-all.c:94-153 | proc | Y | partial | SP | PT specific_ss | O |
| arm host features, cap_* | target/arm/kvm.c:52-69 | proc | Y | n/a | SH (I) | PT | O |

### F. Main loop, AioContext, timers, RCU, coroutines

| Symbol | file:line | lifetime | mut | factor | iso | lib | ev |
|---|---|---|---|---|---|---|---|
| qemu_aio_context, qemu_notify_bh | util/main-loop.c:168-169 | proc-once | Y | partial | SP | TI libqemuutil | O |
| gpollfds, mloop, glib_pollfds_idx/n | util/main-loop.c:191,238,287-288 | proc | Y | partial | SP | TI | O |
| iohandler_ctx | util/main-loop.c:655 | proc-once | Y | partial | SP | TI | O |
| main_loop_poll_notifiers, sigwinch_notifiers | util/main-loop.c:585,128 | proc | Y | yes | SP | TI | O |
| GSources attached to the glib default context | util/main-loop.c:213-219,292,333,499 | proc (glib) | Y | partial | SP | external glib | O |
| my_aiocontext (TLS, assert-once) | util/async.c:724,741 | thread | Y | n/a | SP | TI | O |
| global_aio_wait | util/aio-wait.c:29 | proc | Y | partial | SP | TI | O |
| main_loop_tlg, qemu_clocks[] | util/qemu-timer.c:58-59 | proc | Y | partial | SP | TI | O |
| timers_state (virtual clock) | system/cpu-timers.c:267 | proc | Y | partial | SP | TI libsystem | O |
| rcu_gp_ctr, registry, call queue, rcu_reader TLS | util/rcu.c:49-76,209-211,72 | proc | Y | no | SH as a single process service | TI | O |
| coroutine global_pool, local_pool TLS | util/qemu-coroutine.c:60-68 | proc/thread | Y | n/a | SH | TI | O |
| fdmon-poll TLS, need_io_uring | util/fdmon-poll.c:24-27; util/aio-posix.c:769 | thread/proc | Y | n/a | SH | TI | O |

Notes on group F:

- The `call_rcu` thread starts from a constructor (`util/rcu.c:438,488`).
- The virtual clock is vmstate-registered at `system/cpu-timers.c:274`.

### G. Runstate, vmstate, migration

| Symbol | file:line | lifetime | mut | factor | iso | lib | ev |
|---|---|---|---|---|---|---|---|
| current_run_state, vmstop_requested, vmstop_lock | system/runstate.c:73-77 | mach | Y | yes | PM | TI | O |
| *_requested flags, shutdown_*, notifier lists | system/runstate.c:566-584 | mach | Y | yes | PM | TI | O |
| vm_change_state_head, exit_notifiers | system/runstate.c:310,70 | proc | Y | yes | PM | TI | O |
| runstate_valid_transitions | system/runstate.c:195 | proc | init once | n/a | SH | TI | O |
| savevm_state | migration/savevm.c:272 | proc | Y | partial | SP | TI libmigration | O |
| current_migration/incoming, blockers, notifiers | migration/migration.c:73-97 | proc-once | Y | partial | SP | TI | O |
| global_state, ram_state, mig_stats, cpr_state | migration/global_state.c:39; ram.c:470; migration-stats.c:19; cpr.c:26-27 | proc | Y | partial | SP | TI | O |
| replay_mode/state/file, replay mutex | replay/replay.c:29-39; replay-internal.c:25-32 | proc | Y | partial | SP | TI | O |

### H. Error, logging, trace

| Symbol | file:line | lifetime | mut | factor | iso | lib | ev |
|---|---|---|---|---|---|---|---|
| error_abort / error_fatal (exit(1)) | util/error.c:20-21,37-41 | proc | sentinel | n/a | SP for Python (kills the host process) | TI | O |
| cur_loc, std_loc (not TLS) | util/error-report.c:83-86 | proc | Y | partial | SP | TI | O |
| message_with_timestamp, error_with_guestname, error_guest_name | util/error-report.c:28-30 | proc | Y | yes | PM | TI | O |
| g_set_prgname, g_log_set_default_handler | util/error-report.c:438-445 | proc (glib) | Y | no | SP | external glib | O |
| qemu_loglevel, global_file/filename, debug_regions | util/log.c:41-49 (ctor :185) | proc | Y | partial | SP | TI | O |
| trace event_groups, next_id, dstate counters | trace/control.c:31-43 | proc | Y | no | SP | TI libqemuutil | O |
| simple-trace buffer and thread | trace/simple.c:40-58 | proc | Y | no | SP | TI | O |

### I. Monitor, chardev, block, net, UI (touched by qemu_init)

| Symbol | file:line | lifetime | mut | factor | iso | lib | ev |
|---|---|---|---|---|---|---|---|
| qmp_commands (ctor-registered) | monitor/qmp.c:76; monitor/qmp-cmds.c:194 | proc | Y | partial | SP | TI libqmp | O |
| mon_list, monitor_lock, qmp_dispatcher_co, mon_iothread | monitor/monitor.c:58-80 | proc | Y | partial | SP | TI | O |
| mon_fdsets | monitor/fds.c:61-62 | proc | Y | yes | PM | TI | O |
| muxes_opened, term_escape_char | chardev/char-mux.c:42,99 | proc | Y | yes | PM | TI libchardev | O |
| stdio termios state | chardev/char-stdio.c:44-49 | OS-proc | Y | no | SP | TI | O |
| bdrv_drivers, all/graph_bdrv_states, use_bdrv_whitelist | block.c:72-80,114 | proc | Y | partial | SP | TI libblock | O |
| graph_lock | block/graph-lock.c:28-77 | proc | Y | no | SP | TI | O |
| block_backends, monitor_block_backends | block/block-backend.c:112,119 | proc | Y | partial | PM | TI | O |
| monitor_bdrv_states | blockdev.c:68 | proc | Y | partial | PM | TI | O |
| net_clients, nd_table, nb_nics | net/net.c:67-83 | mach | Y | yes | PM | TI | O |
| audiodevs, default_audio_be | audio/audio.c:34-51 | proc | Y | yes | PM | TI | O |
| display_state, consoles, dpys | ui/console.c:78-79,1392 | proc | Y | partial | SP | TI libui | O |
| input handlers, kbd_queue | ui/input.c:39-50 | proc | Y | partial | PM | TI | O |
| gdbserver_state, gdbserver_system_state | gdbstub/gdbstub.c:59; gdbstub/system.c:42 | proc | Y | partial | PM | TI | O |
| qtest state | system/qtest.c:54-70 | proc | Y | yes | PM | TI | O |

### J. Process and OS state (subprocess-only by nature)

| Symbol | file:line | lifetime | mut | factor | iso | lib | ev |
|---|---|---|---|---|---|---|---|
| SIGPIPE ignored | os-posix.c:43-49 (called from runstate.c:1131) | OS-proc | — | no | SP | TI libblockdev | O |
| SIGINT/HUP/TERM handlers (override Python's) | os-posix.c:57-67 (from vl.c:2720) | OS-proc | — | no | SP | TI | O |
| signal mask SIG_BLOCK + signalfd | util/main-loop.c:100-125 | OS-proc/thread | — | no | SP | TI | O |
| SIGBUS handler, PR_MCE_KILL | system/cpus.c:344-355 | OS-proc | — | no | SP | TI | O |
| SIGWINCH | util/main-loop.c:136-145 | OS-proc | — | no | SP | TI | O |
| sigbus_oldact, memset contexts | util/oslib-posix.c:68-95 | OS-proc | Y | no | SP | TI | O |
| RLIMIT_NOFILE | os-posix.c:260 | OS-proc | — | no | SP | TI | O |
| PR_SET_TIMERSLACK | util/qemu-timer.c:677-679 | OS-proc | — | no | SP | TI | O |
| daemonize, chroot, runas | os-posix.c:93-95,175,198-199 | OS-proc | Y | no | SP | TI | O |
| pid_file + unlink notifier | system/vl.c:1625-1630 | OS-proc | Y | no | SP | TI | O |
| atexit(qemu_run_exit_notifiers) | system/runstate.c:1116 | OS-proc | — | no | SP | TI | O |
| pthread_atfork + call_rcu thread at load | util/rcu.c:488-495 | OS-proc | — | no | SP | TI | O |
| exec_dir (/proc/self/exe = python under bindings) | util/cutils.c:1037 | proc-once | Y | yes | PM | TI | O |
| data_dir[16], data_dir_idx | util/datadir.c:30-31 | proc | Y | yes | PM | TI | O |
| gnutls_global_init | crypto/init.c:46 | OS-proc (refcounted) | — | n/a | SH (I) | TI | O |

### K. Device-model statics (sample only, not exhaustive)

These show that board and device code has ad-hoc statics. Factoring
must sweep `hw/` per board.

| Symbol | file:line | lifetime | mut | factor | iso | lib | ev |
|---|---|---|---|---|---|---|---|
| smmuv3_dev_id | hw/arm/virt.c:260 | proc | Y | yes | PM | PT system_arm | O |
| gpio_key_dev | hw/arm/virt.c:1588 | proc | Y | yes | PM | PT | O |
| index | hw/char/serial-isa.c:58; hw/char/parallel.c:499 | proc | Y | yes | PM | TI | O |
| vapic | hw/intc/apic_common.c:258 | proc | Y | yes | PM | PT | O |
| undescribed_led_id | hw/misc/led.c:149 | proc | Y | yes | PM | TI | O |

### L. Shareable read-mostly or process-service state (SH)

- qobject dispatch tables: `qobject/qobject.c:28,46`.
- Host CPU detection: `cpuinfo` in `util/cpuinfo-*.c`,
  `util/cacheflush.c:16-19,121,130`, `util/bufferiszero.c:86-87`.
- Lock-profiler function pointers: `util/qsp.c:127-134`. They are
  process-wide; enabling qsp affects every user.
- RCU and coroutine pools: a single process service. They are not
  per-instance, but sharing them is safe.
- TypeInfo, ObjectClass after class_init (I: no runtime class mutation
  found by `rg`), hw_compat arrays, QemuOptsList descriptors.
  - Their `.head` lists are mutable parse state and are not shareable.
- `runstate_valid_transitions` after init.
- External libraries: glib and pixman code. glib also holds process
  state: the default context, the log handler and prgname.

## Shareable vs per-target split

### By library (O: meson.build:4209-4227, 4248-4302, 4532-4545)

TI (libqom, libqemuutil, libhwcore, libsystem, common_all,
libmigration, libblock, libblockdev, libqmp, libchardev, libui,
libaudio):

- These hold groups A–J almost entirely, including TCG and accel/tcg.
- Sharing these libraries as code is fine.
- Sharing their data means one QOM world, one machine phase, one memory
  map, one CPU list, one BQL, one main loop and one TCG context.
- In other words, one machine per copy of the data.

PT (libqemu-<target>, system_<arch>, common_<arch>, stubs_<arch>,
specific_ss):

- The TCG frontend globals (TCGv) and the target's one-shot initialize.
- The target-info value.
- KVM/HVF/WHPX accelerator state and host-feature caches.
- Board and SoC statics.
- The per-target QOM types, which register into the TI type table.

### Truly stateless or SH, shareable between extension modules

- Only the code itself, plus group L.

### U33 hazards (I unless marked)

1. libqemuutil contains `stub_ss` (O `meson.build:3854`). The stubs
   define duplicate globals and functions:
   - `stubs/cpus-queue.c` defines a second `cpus_queue`;
   - `stubs/iothread-lock.c` defines stub `bql_locked`, `bql_lock_impl`
     and `mutex_is_bql`.
   - Static archives pick the real object first; a shared `.so` would
     not resolve the same way.
   - So a shared core `.so` must leave stubs out, or put them in a
     separate `--as-needed` archive.
2. With a shared core, every per-target module's constructors register
   into one table.
   - Example: arm and aarch64 both link system_arm, so the same type
     would be registered twice.
   - That aborts at `qom/object.c:107-110`.
   - Trace groups and QMP command registration would also run more than
     once.
3. Two target-info types in one QOM table give a fatal "more than one
   target-info" (O `target-info-qom.c:46-51`).
   - A loader would have to call `target_info_qom_set_target_info`
     (`:57`) itself, as `tests/unit/test-multi-target.c:46` does.
4. `tcg_target_initialized` is a single bool
   (`accel/tcg/cpu-exec.c:1065`), so a second target's TCG globals are
   never set up.
5. The prototype module exports about 25k symbols
   (pyqemu-prototype.md:249).
   - If anything loads it with RTLD_GLOBAL, or a shared core exports
     internals, symbols interpose across modules.
   - Hidden visibility and a version script are needed.

## Subprocess-forcing set (today, without factoring)

1. QOM world: type_table, the root and internal_root, target_info_ptr,
   module init lists and `modules_init_done`, constructor registration.
2. Machine singletons:
   - machine_phase, current_machine, the qdev_get_machine and peripheral
     caches;
   - main_system_bus, root_reset_container, object_compat_props;
   - migration_object_init, target_page, machine_memory_init.
3. Memory: system_memory, system_io, address_space_memory/io, ram_list,
   flat_views, memory_listeners, the transaction depth.
4. Execution:
   - cpus_queue and the CPU list locks, the BQL and `bql_locked`,
     cpus_accel;
   - TCG context, region and tb state, tcg_target_initialized, the
     target TCGv globals;
   - use_icount, the KVM state.
5. Event loop:
   - qemu_aio_context, iohandler_ctx, main_loop_tlg, qemu_clocks,
     timers_state;
   - the glib default context, my_aiocontext.
6. Lifecycle: runstate and requests, savevm_state, the migration
   singletons, replay.
7. Error paths: error_fatal → exit(1) (1347 call sites, about 444 of
   them in hw/arm), cur_loc, the glib log handler.
8. OS process: signals and the signal mask, signalfd, SIGBUS, rlimits,
   prctl, atexit, atfork, the call_rcu thread, stdio termios, pidfile
   and daemonize.
9. Teardown is incomplete: `qemu_cleanup` leaves "TODO: unref root
   container" (O `system/runstate.c:1138-1183`). Re-init in one process
   is not possible.

Factoring cost indicator (O, lines matching, excluding tests):

| Symbol | All lines | hw/ | hw/arm | target/ |
|---|---|---|---|---|
| get_system_memory | 432 | 420 | 135 | — |
| address_space_memory | 354 | — | — | — |
| QEMU_CLOCK_VIRTUAL | 366 | — | — | — |
| qdev_get_machine | 239 | — | — | — |
| serial_hd | 185 | — | — | — |
| CPU_FOREACH | 178 | — | — | — |
| first_cpu | 156 | — | — | — |
| current_machine | 155 | — | — | — |
| nd_table/nic helpers | 145 | — | — | — |
| drive_get | 98 | — | — | — |
| qemu_get_aio_context | 96 | — | — | — |
| qemu_register_reset | 87 | — | — | — |
| qemu_find_file | 53 | — | — | — |
| error_fatal | 1347 | 1180 | 444 | 12 |

## Implications

### D1 (subprocess first, hybrid later)

- Confirmed by code. Every SP item above is per-process, and several
  fail loudly on a second use.
- A "hybrid" that shares TI libraries can share code pages, either
  through one `.so` mapped by several processes or one core `.so` per
  process.
- It cannot share machine state. In-process multi-machine means
  factoring groups A–J into a context object, at upstream scale (counts
  above).
- U75 should record that as a separate, upstream-led track.

### U11 (binding boundary, D17 A now)

- The raw module is single-shot per process. The wrapper must hold a
  process-level guard against a second qemu_init or machine (O asserts
  above).
- Python must never reach `error_fatal` or `error_abort` (D11). Paths
  from qemu_init still do, so a failure there ends the child process.
- The module expects to own the main thread's main loop, the BQL and
  the signal setup.
- `exec_dir` resolves to the Python binary, so firmware and keymap
  lookup needs explicit data dirs (`util/datadir.c`, `-L`) (I).
- The parent package should be pure Python plus IPC and should not
  import `_qemu_<target>`. Importing it starts call_rcu and atfork (I).

### U33 (option C)

C gives code dedup and one image for several targets. It does not give
several machines. Viable shapes, not chosen here:

- **C1**: a shared core `.so` plus per-target `.so`, with one target
  selected per process when the child starts.
  - Needs stub separation, hidden visibility, guarded registration and
    a target-info selection call.
- **C2**: a single multi-target extension modelled on upstream
  `multi_target_*` (meson.build:4357-4360, 4653-4659).
  - Upstream already proves linking; it still runs one target per
    process.
- **C3**: stay on A, one static extension per target, and accept
  duplicated code.

### U34 (subprocess isolation and IPC)

- Start children with spawn, forkserver or exec, never fork after
  import. The reasons are atfork, the threads and the BQL held by the
  importing thread (I).
- One machine and one main loop per child. The child's main thread runs
  qemu_main_loop.
- Signals belong to the child. The parent must not expect SIGINT
  semantics inside the child.
- Each child has its own virtual clock (`timers_state`) and icount
  mode. D5's clock-synchronized mode must use IPC barriers (fits U45).

### U35

- Assert isolation through behaviour: separate PIDs, independent
  runstate, independent virtual clocks, no shared fds.
- Distinct pointers alone do not prove it.

## Files a future in-process factoring would touch

- QOM and modules:
  - `qom/object.c:83-87,1849,1865,3242`;
  - `qom/compat-properties.c:26`;
  - `util/module.c:39-46,120-121,213,317`;
  - `include/qemu/module.h:28-40`;
  - `target-info-qom.c:37-59`;
  - `page-vary-common.c:28-66`.
- Machine and qdev:
  - `hw/core/machine.c:238,1709`;
  - `hw/core/qdev.c:44-45,162,267,843,868-878`;
  - `hw/core/qdev-properties.c:983`;
  - `hw/core/sysbus.c:313`;
  - `hw/core/reset.c:37`;
  - `hw/core/resettable.c:39-40`;
  - `hw/core/loader.c:76,993-994`;
  - `hw/core/numa.c:52-59`;
  - `hw/core/cpu-common.c:178`;
  - `system/qdev-monitor.c:352,363,622`;
  - `system/bootdevice.c:44-47,105,361`.
- CLI:
  - `system/vl.c:169-207,235-777,1296,1495,1625-1630,2205-2240,2868-3895`;
  - `util/qemu-config.c:10-11,77`;
  - `system/globals.c:44-77`;
  - `system/runstate-action.c:16-18`;
  - `system/rtc.c:38-47`.
- Memory:
  - `system/physmem.c:96-104,3109-3125,3647-3660,4393-4400`;
  - `system/memory.c:44-55,1045`.
- Execution:
  - `cpu-common.c:27-124`;
  - `system/cpus.c:65-70,363-372,468-482`;
  - `accel/accel-system.c:57`;
  - `tcg/tcg.c:239-254`;
  - `tcg/region.c:77-85`;
  - `accel/tcg/translate-all.c:41`;
  - `accel/tcg/tb-maint.c:91-188`;
  - `accel/tcg/cpu-exec.c:1065`;
  - `accel/tcg/icount-common.c:47-54`;
  - `target/arm/tcg/translate.c:51-54`;
  - `target/arm/tcg/translate-a64.c:33-38`.
- Event loop:
  - `util/main-loop.c:100-145,168-240,287-288,655`;
  - `util/qemu-timer.c:58-59,670`;
  - `util/async.c:724-742`;
  - `util/aio-wait.c:29`;
  - `system/cpu-timers.c:267-275`.
- Lifecycle:
  - `system/runstate.c:70-77,195,310,566-584,1104-1183`;
  - `migration/savevm.c:272`;
  - `migration/migration.c:73-97,309-321`;
  - `replay/replay.c:29-39`.
- Error, log and trace:
  - `util/error.c:20-41`;
  - `util/error-report.c:28-30,83-86,395-446`;
  - `util/log.c:41-49`;
  - `trace/control.c:31-43`.
- Monitor and backends:
  - `monitor/monitor.c:58-80`;
  - `monitor/qmp.c:62-79`;
  - `monitor/qmp-cmds.c:194`;
  - `block.c:72-114`;
  - `block/graph-lock.c:28-77`;
  - `net/net.c:67-83`;
  - `ui/console.c:78-79`.
- OS:
  - `os-posix.c:43-67,260`;
  - `system/cpus.c:344-355`;
  - `util/rcu.c:425-495`;
  - `util/cutils.c:1037`;
  - `util/datadir.c:30-31`.
- Plus every board and device that calls get_system_memory,
  current_machine, serial_hd, drive_get or nd_table (see the counts).
- For U33 build work specifically:
  - `meson.build:3851-3855` (stub_ss in libqemuutil);
  - `meson.build:4206-4302,4532-4545,4646-4659`;
  - `stubs/meson.build:7,47`.

## Open questions (for the user)

1. Is U33's goal code dedup (C1/C2) or a later step toward in-process
   multi-machine? This inventory says C alone cannot do the second.
2. Should more than one target be selectable in one child process (C2,
   upstream multi-target style), or exactly one target per child
   (C1/A)?
3. Is the in-process single-machine mode (the D1 note: "remains
   available for single-machine tools") supported in the user's
   interpreter process?
   - If so, accept that it takes over the signal handlers, the glib log
     handler and the main thread. Otherwise require a child process
     even for one machine.
4. Should U75 track upstream's single-binary/context work as a
   dependency, or treat in-process multi-machine as out of scope?
5. Firmware and data-dir policy under bindings, given that exec_dir is
   the Python binary?

## Not covered

- linux-user and bsd-user, plugins (`plugins/`), Rust devices (`rust/`),
  semihosting.
- Generated code: trace dstate and qapi marshal tables (only their
  registration was checked).
- Most hw/ device models: group K is a sample only.
- KVM/HVF/WHPX/Xen/MSHV internals beyond the file-scope list.
- UI backends (SDL, GTK, VNC, Spice) in detail. Audio and net backends
  beyond the registries.
- Windows-only code, fuzz/qtest internals.
- ast-grep blind spots: macro-generated globals other than CO_TLS,
  pointer-to-const arrays nested more deeply than the second rule
  handles, and globals defined inside macro bodies.
- No runtime probe was run. "Aborts on second use" is read from
  asserts, not executed.

## Commands run

All commands were read-only. The only writes were to
`/tmp/opencode/u31/`.

- `git log --oneline -1`, `git status --short`.
- `ast-grep scan -r /tmp/opencode/u31/globals.yml --json=stream <dirs>`
  - dirs: qom hw/core system util monitor chardev block blockdev.c block.c
    migration accel trace qapi qobject cpu-common.c cpu-target.c
    page-vary-common.c page-target.c replay crypto io authz audio ui net
    backends gdbstub tcg target/arm;
  - 1907 raw hits, including noise.
- `ast-grep scan -r /tmp/opencode/u31/constptr.yml ...` (mutable
  pointer-to-const; 52 hits).
- `ast-grep scan -r globals.yml hw/arm hw/intc hw/timer hw/char hw/misc`
  (device sample).
- `rg -n 'QEMU_DEFINE(_STATIC)?_CO_TLS' <dirs>`.
- `rg -l '__attribute__\(\(__?constructor__?\)\)' <dirs>`.
- `rg -n 'specific_ss.add' --glob meson.build`.
- Searches in `meson.build`:
  - `rg -n 'python_bindings|qemu_system_libs|qemu-libs|qemu_libs'
    meson.build meson_options.txt`;
  - `rg -n 'static_library\(...' meson.build */meson.build`;
  - `rg -n 'multi.target' meson.build tests/unit/meson.build`.
- Usage counts: `rg -c '<symbol>' hw|hw/arm|target|. -g '*.c'`.
- `sed -n` reads of every file:line cited, plus
  `qemu-old/python/pyqemu/qemu.pyx:255-300` and `README.md:1-40`.
- `todo-mcp task_show qemu:U31`.