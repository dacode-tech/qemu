# cython: language_level=3
# Local harness stub (qemu:U7). Field access on QOM's Object through the
# generated qom.object module (contract 3: fields visible in the defining
# module). Fails while the opaque forward declaration shadows the
# definition on libclang >= 22 (U52 F1). Typed pointer access forces a
# compile-time member lookup.
cimport qom.object as qo

cdef void probe(qo.Object *o):
    cdef qo.Object **pp = &o.parent
    o.ref = 1
