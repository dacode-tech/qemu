# cython: language_level=3
# qemu:U64 (D24, amended): the constants the REG*/FIELD instantiations in
# regmap.h expand to are typed consts, usable from Cython, and C-compile
# against the real registerfields.h under the hw/core/register.c profile.
# A def returning a constant converts it through its C type; with the
# synthesised 'cdef enum pxdgen_anon_toplevel_N' wrappers that type was an
# enum C does not have (incomplete type).  The declarations carry no
# value, so the C asserts below pin the values.
cimport regmap as m

cdef extern from *:
    """
    #include "regmap.h"
    _Static_assert(A_CTRL == 0x00, "A_CTRL");
    _Static_assert(R_CTRL == 0, "R_CTRL");
    _Static_assert(R_CTRL_EN_SHIFT == 0, "R_CTRL_EN_SHIFT");
    _Static_assert(R_CTRL_EN_LENGTH == 1, "R_CTRL_EN_LENGTH");
    _Static_assert(R_CTRL_EN_MASK == 0x1, "R_CTRL_EN_MASK");
    _Static_assert(R_CTRL_MODE_SHIFT == 4, "R_CTRL_MODE_SHIFT");
    _Static_assert(R_CTRL_MODE_LENGTH == 3, "R_CTRL_MODE_LENGTH");
    _Static_assert(R_CTRL_MODE_MASK == 0x70, "R_CTRL_MODE_MASK");
    _Static_assert(A_STATUS == 0x0c, "A_STATUS");
    _Static_assert(R_STATUS == 3, "R_STATUS");
    _Static_assert(R_STATUS_BUSY_SHIFT == 31, "R_STATUS_BUSY_SHIFT");
    _Static_assert(R_STATUS_BUSY_LENGTH == 1, "R_STATUS_BUSY_LENGTH");
    _Static_assert(R_STATUS_BUSY_MASK == 0x80000000u, "R_STATUS_BUSY_MASK");
    _Static_assert(A_BYTE == 0x10 && R_BYTE == 0x10, "REG8");
    _Static_assert(A_HALF == 0x12 && R_HALF == 9, "REG16");
    _Static_assert(A_WIDE == 0x18 && R_WIDE == 3, "REG64");
    _Static_assert(R_WIDE_HI_SHIFT == 32, "R_WIDE_HI_SHIFT");
    _Static_assert(R_WIDE_HI_LENGTH == 32, "R_WIDE_HI_LENGTH");
    _Static_assert(R_WIDE_HI_MASK == 0xffffffff00000000ULL, "R_WIDE_HI_MASK");
    _Static_assert(sizeof(R_WIDE_HI_MASK) == 8, "R_WIDE_HI_MASK width");
    """

cdef unsigned long a = m.A_CTRL + m.A_STATUS + m.A_BYTE + m.A_HALF + m.A_WIDE
cdef unsigned long r = m.R_CTRL + m.R_STATUS + m.R_BYTE + m.R_HALF + m.R_WIDE
cdef unsigned long f = (m.R_CTRL_EN_SHIFT + m.R_CTRL_EN_LENGTH
                        + m.R_CTRL_EN_MASK + m.R_CTRL_MODE_SHIFT
                        + m.R_CTRL_MODE_LENGTH + m.R_CTRL_MODE_MASK
                        + m.R_STATUS_BUSY_SHIFT + m.R_STATUS_BUSY_LENGTH
                        + m.R_STATUS_BUSY_MASK)
cdef unsigned long long w = (m.R_WIDE_HI_SHIFT + m.R_WIDE_HI_LENGTH
                             + m.R_WIDE_HI_MASK)


def a_ctrl():
    return m.A_CTRL


def r_ctrl_mode_mask():
    return m.R_CTRL_MODE_MASK


def r_status_busy_mask():
    return m.R_STATUS_BUSY_MASK


def r_wide_hi_mask():
    return m.R_WIDE_HI_MASK
