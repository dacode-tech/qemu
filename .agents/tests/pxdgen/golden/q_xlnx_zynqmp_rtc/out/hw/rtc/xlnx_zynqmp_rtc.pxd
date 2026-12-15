from libc.stdint cimport uint32_t as uint32_t

cdef extern from "hw/rtc/xlnx-zynqmp-rtc.h":
    const int A_SET_TIME_WRITE
    const int R_SET_TIME_WRITE
    const int A_SET_TIME_READ
    const int R_SET_TIME_READ
    const int A_CALIB_WRITE
    const int R_CALIB_WRITE
    const int R_CALIB_WRITE_FRACTION_EN_SHIFT
    const int R_CALIB_WRITE_FRACTION_EN_LENGTH
    const int R_CALIB_WRITE_FRACTION_EN_MASK
    const int R_CALIB_WRITE_FRACTION_DATA_SHIFT
    const int R_CALIB_WRITE_FRACTION_DATA_LENGTH
    const int R_CALIB_WRITE_FRACTION_DATA_MASK
    const int R_CALIB_WRITE_MAX_TICK_SHIFT
    const int R_CALIB_WRITE_MAX_TICK_LENGTH
    const int R_CALIB_WRITE_MAX_TICK_MASK
    const int A_CALIB_READ
    const int R_CALIB_READ
    const int R_CALIB_READ_FRACTION_EN_SHIFT
    const int R_CALIB_READ_FRACTION_EN_LENGTH
    const int R_CALIB_READ_FRACTION_EN_MASK
    const int R_CALIB_READ_FRACTION_DATA_SHIFT
    const int R_CALIB_READ_FRACTION_DATA_LENGTH
    const int R_CALIB_READ_FRACTION_DATA_MASK
    const int R_CALIB_READ_MAX_TICK_SHIFT
    const int R_CALIB_READ_MAX_TICK_LENGTH
    const int R_CALIB_READ_MAX_TICK_MASK
    const int A_CURRENT_TIME
    const int R_CURRENT_TIME
    const int A_CURRENT_TICK
    const int R_CURRENT_TICK
    const int R_CURRENT_TICK_VALUE_SHIFT
    const int R_CURRENT_TICK_VALUE_LENGTH
    const int R_CURRENT_TICK_VALUE_MASK
    const int A_ALARM
    const int R_ALARM
    const int A_RTC_INT_STATUS
    const int R_RTC_INT_STATUS
    const int R_RTC_INT_STATUS_ALARM_SHIFT
    const int R_RTC_INT_STATUS_ALARM_LENGTH
    const int R_RTC_INT_STATUS_ALARM_MASK
    const int R_RTC_INT_STATUS_SECONDS_SHIFT
    const int R_RTC_INT_STATUS_SECONDS_LENGTH
    const int R_RTC_INT_STATUS_SECONDS_MASK
    const int A_RTC_INT_MASK
    const int R_RTC_INT_MASK
    const int R_RTC_INT_MASK_ALARM_SHIFT
    const int R_RTC_INT_MASK_ALARM_LENGTH
    const int R_RTC_INT_MASK_ALARM_MASK
    const int R_RTC_INT_MASK_SECONDS_SHIFT
    const int R_RTC_INT_MASK_SECONDS_LENGTH
    const int R_RTC_INT_MASK_SECONDS_MASK
    const int A_RTC_INT_EN
    const int R_RTC_INT_EN
    const int R_RTC_INT_EN_ALARM_SHIFT
    const int R_RTC_INT_EN_ALARM_LENGTH
    const int R_RTC_INT_EN_ALARM_MASK
    const int R_RTC_INT_EN_SECONDS_SHIFT
    const int R_RTC_INT_EN_SECONDS_LENGTH
    const int R_RTC_INT_EN_SECONDS_MASK
    const int A_RTC_INT_DIS
    const int R_RTC_INT_DIS
    const int R_RTC_INT_DIS_ALARM_SHIFT
    const int R_RTC_INT_DIS_ALARM_LENGTH
    const int R_RTC_INT_DIS_ALARM_MASK
    const int R_RTC_INT_DIS_SECONDS_SHIFT
    const int R_RTC_INT_DIS_SECONDS_LENGTH
    const int R_RTC_INT_DIS_SECONDS_MASK
    const int A_ADDR_ERROR
    const int R_ADDR_ERROR
    const int R_ADDR_ERROR_STATUS_SHIFT
    const int R_ADDR_ERROR_STATUS_LENGTH
    const int R_ADDR_ERROR_STATUS_MASK
    const int A_ADDR_ERROR_INT_MASK
    const int R_ADDR_ERROR_INT_MASK
    const int R_ADDR_ERROR_INT_MASK_MASK_SHIFT
    const int R_ADDR_ERROR_INT_MASK_MASK_LENGTH
    const int R_ADDR_ERROR_INT_MASK_MASK_MASK
    const int A_ADDR_ERROR_INT_EN
    const int R_ADDR_ERROR_INT_EN
    const int R_ADDR_ERROR_INT_EN_MASK_SHIFT
    const int R_ADDR_ERROR_INT_EN_MASK_LENGTH
    const int R_ADDR_ERROR_INT_EN_MASK_MASK
    const int A_ADDR_ERROR_INT_DIS
    const int R_ADDR_ERROR_INT_DIS
    const int R_ADDR_ERROR_INT_DIS_MASK_SHIFT
    const int R_ADDR_ERROR_INT_DIS_MASK_LENGTH
    const int R_ADDR_ERROR_INT_DIS_MASK_MASK
    const int A_CONTROL
    const int R_CONTROL
    const int R_CONTROL_BATTERY_DISABLE_SHIFT
    const int R_CONTROL_BATTERY_DISABLE_LENGTH
    const unsigned int R_CONTROL_BATTERY_DISABLE_MASK
    const int R_CONTROL_OSC_CNTRL_SHIFT
    const int R_CONTROL_OSC_CNTRL_LENGTH
    const int R_CONTROL_OSC_CNTRL_MASK
    const int R_CONTROL_SLVERR_ENABLE_SHIFT
    const int R_CONTROL_SLVERR_ENABLE_LENGTH
    const int R_CONTROL_SLVERR_ENABLE_MASK
    const int A_SAFETY_CHK
    const int R_SAFETY_CHK
    struct _GList:
        pass
    ctypedef _GList GList
    struct _GSList:
        pass
    ctypedef _GSList GSList
    struct _GQueue:
        pass
    ctypedef _GQueue GQueue
    ctypedef struct SysBusDevice:
        pass
    # ctypedef SysBusDevice SysBusDevice
    ctypedef struct MemoryRegion:
        pass
    # ctypedef MemoryRegion MemoryRegion
    struct IRQState:
        pass
    ctypedef IRQState* qemu_irq
    ctypedef struct RegisterInfo:
        pass
    # ctypedef RegisterInfo RegisterInfo
    const char* TYPE_XLNX_ZYNQMP_RTC
    const int XLNX_ZYNQMP_RTC_R_MAX
    # ctypedef XlnxZynqMPRTC XlnxZynqMPRTC
    ctypedef XlnxZynqMPRTC* XlnxZynqMPRTC_autoptr
    ctypedef GList* XlnxZynqMPRTC_listautoptr
    ctypedef GSList* XlnxZynqMPRTC_slistautoptr
    ctypedef GQueue* XlnxZynqMPRTC_queueautoptr
    void glib_autoptr_clear_XlnxZynqMPRTC(XlnxZynqMPRTC*)
    void glib_autoptr_cleanup_XlnxZynqMPRTC(XlnxZynqMPRTC**)
    void glib_autoptr_destroy_XlnxZynqMPRTC(void*)
    void glib_listautoptr_cleanup_XlnxZynqMPRTC(GList**)
    void glib_slistautoptr_cleanup_XlnxZynqMPRTC(GSList**)
    void glib_queueautoptr_cleanup_XlnxZynqMPRTC(GQueue**)
    XlnxZynqMPRTC* XLNX_ZYNQMP_RTC(const void*)
    ctypedef struct XlnxZynqMPRTC:
        SysBusDevice parent_obj
        MemoryRegion iomem
        qemu_irq irq_rtc_int
        qemu_irq irq_addr_error_int
        uint32_t tick_offset
        uint32_t regs[21]
        RegisterInfo regs_info[21]


