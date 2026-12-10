
cdef extern from "regmap.h":
    const int A_CTRL
    const int R_CTRL
    const int R_CTRL_EN_SHIFT
    const int R_CTRL_EN_LENGTH
    const int R_CTRL_EN_MASK
    const int R_CTRL_MODE_SHIFT
    const int R_CTRL_MODE_LENGTH
    const int R_CTRL_MODE_MASK
    const int A_STATUS
    const int R_STATUS
    const int R_STATUS_BUSY_SHIFT
    const int R_STATUS_BUSY_LENGTH
    const unsigned int R_STATUS_BUSY_MASK
    const int A_BYTE
    const int R_BYTE
    const int A_HALF
    const int R_HALF
    const int A_WIDE
    const int R_WIDE
    const int R_WIDE_HI_SHIFT
    const int R_WIDE_HI_LENGTH
    const unsigned long R_WIDE_HI_MASK
    pass


