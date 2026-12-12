# cython: language_level=3
# qemu:U148, qemu:U138: the record with nested named definitions
# cythonizes and C-compiles against main.h; the hoisted types are named
# bare, as fields and as standalone variables.
cimport main as m
cdef m.S27CPU cpu
cdef m.S27ISARegs id
cdef m.S27Inner inner
cpu.core_count = 1
cpu.isar.mvfr0 = 2
cpu.isar.idregs[3] = 3
cpu.inner.x = 4
cpu.reset_fpsid = 5
id = cpu.isar
inner = cpu.inner
cdef int r = m.s27_get(&cpu, &id, &inner)
cdef size_t n = sizeof(m.S27ISARegs) + sizeof(m.S27Inner) + sizeof(m.S27CPU)
