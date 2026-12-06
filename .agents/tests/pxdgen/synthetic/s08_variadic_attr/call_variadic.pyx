# cython: language_level=3
# A variadic call must compile for every attribute form (contract 5).
cimport log as m
m.log_printf(b"%d %d", 1, 2)
m.obj_new_props(b"t", b"a", NULL)
m.plain_variadic(2, 1, 2)
