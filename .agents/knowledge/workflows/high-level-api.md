# High-level API: build, inspect and tear down a machine

Store: `qemu:U20` · Epic: E4 · Design:
[`high-level-api`](../patterns/high-level-api.md) · Status: U20 example
run recorded 2026-12-11.

## When to use

To build a `pyqemu-board` machine from Python, attach and wire devices,
reset it, inspect its state and close it. The example is
[`tests/pyqemu/highlevel_example.py`](../../../tests/pyqemu/highlevel_example.py);
this article is the usage guide and records its output. The object
model, lifetime and error contract are in
[`high-level-api`](../patterns/high-level-api.md) sections 2-4; this
article does not repeat them.

## Prerequisites

- A configured build tree with the `pyqemu` extension for the target.
  The E4 tree is `/media/2TB/mouse/qemu/qemu-wt-u19-build`
  (arm-softmmu, ASan+UBSan, `python_bindings` and `pxdgen` enabled;
  source `/media/2TB/mouse/qemu/qemu-wt-u19`). Its `pyvenv` provides
  Python 3.14.4. The command below uses the main checkout
  `/media/2TB/mouse/qemu/qemu` as the source checkout for
  `pyqemu.board` and the example; the extension comes from the build
  tree. Keep the two source checkouts at the same commit, or point
  `SRC` at the build tree's source.
- The source checkout on `PYTHONPATH`, for `pyqemu.board`, and the
  build tree's `<build>/pyqemu` directory, for `qemu._qemu_<target>`.
- The build tree's `<build>/pc-bios`, which `Machine.local` finds by
  default next to the extension.

The example is pure Python over the built extension; changing only the
example or this article needs no rebuild. If the extension itself
changed, run `ninja -C <build> pyqemu-arm-softmmu` first.

## Run the example

From the source checkout, with the ASan+UBSan build:

```bash
BUILD=/media/2TB/mouse/qemu/qemu-wt-u19-build
SRC=/media/2TB/mouse/qemu/qemu
LD_PRELOAD=$(cc -print-file-name=libasan.so) \
ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 \
UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
PYTHONPATH=$BUILD/pyqemu:$SRC \
PYTHONDONTWRITEBYTECODE=1 \
$BUILD/pyvenv/bin/python3 \
    $SRC/tests/pyqemu/highlevel_example.py arm
```

Drop the `LD_PRELOAD`, `ASAN_OPTIONS` and `UBSAN_OPTIONS` variables for
a build without sanitizers. The target argument selects
`qemu._qemu_<target>`; it must match an extension in the build tree.

Recorded output (stdout, 2026-12-11):

```json
{
  "clock_hz": 25000000,
  "closed_phase": "closed",
  "cpu": [
    "/machine/cpu[0]",
    0
  ],
  "machine": [
    "/machine",
    "ready"
  ],
  "pc_after_reset": 0,
  "sysbus": [
    "/machine/timer0",
    "/machine/uart0"
  ],
  "timer_pid0": "22000000",
  "uart_ibrd": "05000000",
  "uart_ibrd_after_reset": "00000000",
  "uart_pid0": "11000000"
}
```

The ASan build writes one warning to stderr,
`WARNING: ASan doesn't fully support makecontext/swapcontext functions`;
it is not an error. A sanitizer error would fail the run.

## What the example does

1. `Machine.local(target, build)` validates the options, imports the
   extension, runs `qemu_init()` to `-preconfig`, sets the allowlisted
   machine properties, then enters the construction hook and calls
   `build(m)`. The machine reaches machine-ready with the VM stopped
   (P1-P5 in the design note).
2. `build` adds one CPU and one RAM region, a 25 MHz source clock, a
   CMSDK APB timer (pclk, MMIO and IRQ), an or-irq (two input lines)
   and a PL011 (clock and MMIO). The timer's IRQ output connects to the
   or-irq's input line; both MMIO windows are mapped on the system bus.
3. After construction, `m.cpus[0].pc` is 0, `m.sysbus.devices` lists
   the two mapped devices, `m.memory.read` reads the timer's PID0
   (`0x22`) and the UART's PID0 (`0x11`), and the timer's pclk reads
   the propagated 25 MHz.
4. The example writes the PL011 IBRD, reads it back, then calls
   `m.reset()`. The reset clears IBRD and leaves the CPU PC at 0.
5. The `with` block exits and `Machine.close()` releases the wrapper
   registry, drops the machine reference and calls `qemu_cleanup()`
   once; `m.phase` becomes `closed`.

## Test gate

`tests/pyqemu/test_highlevel.py` is the automated gate, and it is the
only gate that covers `Machine.spawn`: spawn and QMP control, the
running-VM `system_reset` with an observable PL011 state, the pre-QMP
exit typing, the construction/report errors, devices and teardown. It
needs pytest in the build tree's venv (not a meson dependency) and
runs from the source checkout:

```bash
SRC=/media/2TB/mouse/qemu/qemu   # source checkout at the build tree's commit
BUILD=<configured ASan+UBSan build tree>
cd "$SRC"
LD_PRELOAD=$(cc -print-file-name=libasan.so) \
ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 \
UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
PYQEMU_PKGDIR=$BUILD/pyqemu \
    $BUILD/pyvenv/bin/python3 -m pytest tests/pyqemu/test_highlevel.py -q
```

Substitute the configured build tree for `BUILD` (and its source
checkout for `SRC` if the main checkout is not at that commit); drop
the `LD_PRELOAD`, `ASAN_OPTIONS` and `UBSAN_OPTIONS` variables for a
build without sanitizers. If pytest is missing from the venv, install
it there with `$BUILD/pyvenv/bin/python3 -m pip install pytest`. The
meson `pyqemu` suite (`$BUILD/run meson test --suite pyqemu`) covers
the local verify and D26/D27, not `Machine.spawn`.

## API at a glance

| Call | What it does |
|---|---|
| `Machine.local(target, build, **opts)` | Build one machine in this process, VM stopped; `datadir`, `ram_size`, `props` |
| `Machine.spawn(target, "module:function", **opts)` | Build in a child process, controlled over QMP; the multi-machine path |
| `m.add_cpu(type, **props)` / `m.add_ram(name, base, size, priority=None, container=None)` / `m.clock(name, hz)` | Hook-only construction of CPUs, RAM and source clocks; `add_ram` maps at `base` in the system memory or in a machine-lifetime `container=` `Region` (a device's region is refused), and only a `priority=` lets it overlap |
| `Device(type, **props)` | Create an unrealized device; hook-only |
| `m.attach(dev, bus=None, name=None)` | Parent and realize a device; hook-only |
| `dev.mmio[n].map(addr)` / `dev.irq_out[n].connect(line)` / `dev.gpio_in(n)` / `dev.clock_in(name).connect(clk)` | Wire the device: connect input clocks before realize; map MMIO and connect IRQ/GPIO through the wrappers |
| `m.cpus` / `m.memory` / `m.sysbus` / `m.props` | Inspect the ready machine; wrappers are new references |
| `m.reset()` / `m.run()` / `m.close()` | Reset while stopped (or request a reset), run one-shot to shutdown, tear down |

## Pitfalls

- **One machine per process (D1).** `Machine.local` imports the
  extension and keeps QEMU initialized; after `close()` the process
  cannot host another machine. Use `Machine.spawn` for several.
- **The hook is not the whole life.** `add_cpu`, `add_ram`, `m.clock`,
  `Device()`, `m.attach` and `Device.destroy` are hook-only. After
  machine-ready, inspect through `m.cpus`, `m.memory`, `m.sysbus` and
  `m.props`; a `Bus.devices` wrapper is a view, never attached or
  destroyed.
- **Close releases the wrappers.** `m.close()` is idempotent and calls
  `qemu_cleanup()` once. A closed wrapper raises `ValueError`; a raw
  low-level handle still held after cleanup raises `RuntimeError` on
  use and leaks its reference when collected.
- **`run()` is one-shot and `reset()` is the stopped path.** In-process
  `run()` blocks until shutdown and returns on shutdown; interactive
  control of a running VM is the spawned machine's QMP path.
  `m.reset()` calls `qemu_system_reset()` while stopped; the running
  request path is QMP `system_reset` on a spawned machine.
- **ASan deliberately does not check leaks here.**
  `detect_leaks=0` is required because QEMU keeps machine-lifetime
  allocations (and D26 keeps a failed CPU). The `makecontext` warning
  is ASan's, not a sanitizer report.
- **The example is not the test gate.** The pytest suite
  `tests/pyqemu/test_highlevel.py` is the automated gate (see the Test
  gate section); the example is a manual, recorded run.

## References

- [`high-level-api`](../patterns/high-level-api.md) — object model,
  lifetime and error rules, hook phases, U17-U20 mapping
- [`pyqemu`](../../skills/pyqemu/SKILL.md) — domain rules
- `pyqemu/board.py` — the public wrappers
- [`tests/pyqemu/highlevel_example.py`](../../../tests/pyqemu/highlevel_example.py)
  — the example in this article
- `tests/pyqemu/test_highlevel.py`, `tests/pyqemu/highlevel_build.py`
  — the automated suite and its build callables
- `.agents/decisions.md` — D1, D8, D11, D20, D25, D26, D27
- `docs/devel/qom.rst`, `docs/devel/qdev-api.rst`,
  `docs/devel/memory.rst`, `docs/devel/reset.rst` — QEMU's own
  object/device/memory/reset documentation
