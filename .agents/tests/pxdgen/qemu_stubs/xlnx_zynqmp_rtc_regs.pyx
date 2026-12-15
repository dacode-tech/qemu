# cython: language_level=3
# Local harness stub (qemu:U106, D24 opt-in real device header). The
# A_*/R_*/_SHIFT/_LENGTH/_MASK constants the REG32/FIELD instantiations
# of include/hw/rtc/xlnx-zynqmp-rtc.h expand to are typed consts, usable
# from Cython, and C-compile against the real header under the
# hw/rtc/xlnx-zynqmp-rtc.c profile (osdep included).  The declarations
# carry no value, so the C asserts below pin the values the header
# defines.  R_CONTROL_BATTERY_DISABLE_MASK (bit 31) is the unsigned int
# enumerator; XLNX_ZYNQMP_RTC_R_MAX and TYPE_XLNX_ZYNQMP_RTC are the
# -f defines constants (D14).
cimport hw.rtc.xlnx_zynqmp_rtc as m

cdef extern from *:
    """
    _Static_assert(A_SET_TIME_WRITE == 0x0 && R_SET_TIME_WRITE == 0,
                   "SET_TIME_WRITE");
    _Static_assert(A_CALIB_WRITE == 0x8 && R_CALIB_WRITE == 2,
                   "CALIB_WRITE");
    _Static_assert(R_CALIB_WRITE_FRACTION_EN_SHIFT == 20, "FRACTION_EN");
    _Static_assert(R_CALIB_WRITE_FRACTION_EN_LENGTH == 1, "FRACTION_EN");
    _Static_assert(R_CALIB_WRITE_FRACTION_EN_MASK == 0x100000,
                   "FRACTION_EN");
    _Static_assert(R_CALIB_WRITE_FRACTION_DATA_SHIFT == 16, "FRAC_DATA");
    _Static_assert(R_CALIB_WRITE_FRACTION_DATA_LENGTH == 4, "FRAC_DATA");
    _Static_assert(R_CALIB_WRITE_FRACTION_DATA_MASK == 0xf0000,
                   "FRAC_DATA");
    _Static_assert(R_CALIB_WRITE_MAX_TICK_MASK == 0xffff, "MAX_TICK");
    _Static_assert(A_CURRENT_TICK == 0x14 && R_CURRENT_TICK == 5,
                   "CURRENT_TICK");
    _Static_assert(R_RTC_INT_STATUS_ALARM_MASK == 0x2, "INT_STATUS");
    _Static_assert(R_RTC_INT_STATUS_SECONDS_MASK == 0x1, "INT_STATUS");
    _Static_assert(A_ADDR_ERROR_INT_DIS == 0x3c
                   && R_ADDR_ERROR_INT_DIS == 15, "ADDR_ERROR_INT_DIS");
    _Static_assert(A_CONTROL == 0x40 && R_CONTROL == 16, "CONTROL");
    _Static_assert(R_CONTROL_BATTERY_DISABLE_SHIFT == 31, "BATTERY");
    _Static_assert(R_CONTROL_BATTERY_DISABLE_LENGTH == 1, "BATTERY");
    _Static_assert(R_CONTROL_BATTERY_DISABLE_MASK == 0x80000000u,
                   "BATTERY");
    _Static_assert(R_CONTROL_OSC_CNTRL_SHIFT == 24, "OSC_CNTRL");
    _Static_assert(R_CONTROL_OSC_CNTRL_LENGTH == 4, "OSC_CNTRL");
    _Static_assert(R_CONTROL_OSC_CNTRL_MASK == 0xf000000, "OSC_CNTRL");
    _Static_assert(R_CONTROL_SLVERR_ENABLE_MASK == 0x1, "SLVERR");
    _Static_assert(A_SAFETY_CHK == 0x50 && R_SAFETY_CHK == 20,
                   "SAFETY_CHK");
    _Static_assert(XLNX_ZYNQMP_RTC_R_MAX == 21, "R_MAX");
    """

cdef unsigned long a = (m.A_SET_TIME_WRITE + m.A_CALIB_WRITE
                        + m.A_CURRENT_TICK + m.A_ADDR_ERROR_INT_DIS
                        + m.A_CONTROL + m.A_SAFETY_CHK)
cdef unsigned long r = (m.R_SET_TIME_WRITE + m.R_CALIB_WRITE
                        + m.R_CURRENT_TICK + m.R_ADDR_ERROR_INT_DIS
                        + m.R_CONTROL + m.R_SAFETY_CHK)
cdef unsigned long f = (m.R_CALIB_WRITE_FRACTION_EN_SHIFT
                        + m.R_CALIB_WRITE_FRACTION_EN_LENGTH
                        + m.R_CALIB_WRITE_FRACTION_EN_MASK
                        + m.R_CALIB_WRITE_FRACTION_DATA_MASK
                        + m.R_CALIB_WRITE_MAX_TICK_MASK
                        + m.R_RTC_INT_STATUS_ALARM_MASK
                        + m.R_RTC_INT_STATUS_SECONDS_MASK
                        + m.R_CONTROL_BATTERY_DISABLE_SHIFT
                        + m.R_CONTROL_BATTERY_DISABLE_LENGTH
                        + m.R_CONTROL_BATTERY_DISABLE_MASK
                        + m.R_CONTROL_OSC_CNTRL_MASK
                        + m.R_CONTROL_SLVERR_ENABLE_MASK)
cdef unsigned int regs[m.XLNX_ZYNQMP_RTC_R_MAX]
cdef const char *type_name = m.TYPE_XLNX_ZYNQMP_RTC


def a_control():
    return m.A_CONTROL


def r_calib_write_fraction_data_mask():
    return m.R_CALIB_WRITE_FRACTION_DATA_MASK


def r_control_battery_disable_mask():
    return m.R_CONTROL_BATTERY_DISABLE_MASK


def r_max():
    return m.XLNX_ZYNQMP_RTC_R_MAX
