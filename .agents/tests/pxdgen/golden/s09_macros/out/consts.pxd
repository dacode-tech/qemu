
cdef extern from "consts.h":
    const int S09_CONSTS_H
    const long MAC_INT = 42
    const unsigned long MAC_HEX = 0x1F
    const double MAC_FLOAT = 1.5
    const int MAC_STR
    const int MAC_FN(...)
    const int MAC_EXPR
    int consts_dummy()


