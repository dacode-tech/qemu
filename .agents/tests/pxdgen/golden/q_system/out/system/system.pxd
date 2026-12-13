from libc.stdint cimport uint8_t as uint8_t
from libc.stdint cimport int32_t as int32_t
from libc.stddef cimport size_t as size_t
from libc.stdint cimport uint32_t as uint32_t

cdef extern from "system/system.h":
    ctypedef struct QemuUUID:
        pass
    # ctypedef QemuUUID QemuUUID
    ctypedef struct Notifier:
        pass
    # ctypedef Notifier Notifier
    ctypedef struct QemuOpts:
        pass
    # ctypedef QemuOpts QemuOpts
    ctypedef enum QEMUClockType:
        pass
    # ctypedef QEMUClockType QEMUClockType
    ctypedef struct Chardev:
        pass
    # ctypedef Chardev Chardev
    ctypedef struct DeviceState:
        pass
    # ctypedef DeviceState DeviceState
    ctypedef struct Error:
        pass
    # ctypedef Error Error
    ctypedef struct Object:
        pass
    # ctypedef Object Object
    ctypedef struct QemuOptsList:
        pass
    # ctypedef QemuOptsList QemuOptsList
    extern int only_migratable
    extern const char* qemu_name
    extern QemuUUID qemu_uuid
    extern bint qemu_uuid_set
    const char* qemu_get_vm_name()
    void qemu_add_exit_notifier(Notifier*)
    void qemu_remove_exit_notifier(Notifier*)
    void qemu_add_machine_init_done_notifier(Notifier*)
    void qemu_remove_machine_init_done_notifier(Notifier*)
    void configure_rtc(QemuOpts*)
    void qemu_init_subsystems()
    extern int autostart
    ctypedef enum VGAInterfaceType:
        VGA_NONE = 0
        VGA_STD = 1
        VGA_CIRRUS = 2
        VGA_VMWARE = 3
        VGA_XENFB = 4
        VGA_QXL = 5
        VGA_TCX = 6
        VGA_CG3 = 7
        VGA_DEVICE = 8
        VGA_VIRTIO = 9
        VGA_TYPE_MAX = 10
    # ctypedef VGAInterfaceType VGAInterfaceType
    extern int vga_interface_type
    extern bint vga_interface_created
    extern int graphic_width
    extern int graphic_height
    extern int graphic_depth
    extern int display_opengl
    extern const char* keyboard_layout
    extern uint8_t* boot_splash_filedata
    extern bint enable_cpu_pm
    extern QEMUClockType rtc_clock
    ctypedef enum MlockState:
        MLOCK_OFF = 0
        MLOCK_ON = 1
        MLOCK_ON_FAULT = 2
    # ctypedef MlockState MlockState
    bint should_mlock(MlockState)
    bint is_mlock_on_fault(MlockState)
    extern MlockState mlock_state
    ctypedef struct QEMUOptionRom:
        const char* name
        int32_t bootindex
    # ctypedef QEMUOptionRom QEMUOptionRom
    extern QEMUOptionRom option_rom[16]
    extern int nb_option_roms
    extern const char* prom_envs[128]
    extern unsigned int nb_prom_envs
    Chardev* serial_hd(int)
    extern Chardev* parallel_hds[3]
    void add_boot_device_path(int32_t, DeviceState*, const char*)
    char* get_boot_devices_list(size_t*)
    DeviceState* get_boot_device(uint32_t)
    void check_boot_index(int32_t, Error**)
    void del_boot_device_path(DeviceState*, const char*)
    void device_add_bootindex_property(Object*, int32_t*, const char*, const char*, DeviceState*)
    void restore_boot_order(void*)
    void validate_bootdevices(const char*, Error**)
    void add_boot_device_lchs(DeviceState*, const char*, uint32_t, uint32_t, uint32_t)
    void del_boot_device_lchs(DeviceState*, const char*)
    char* get_boot_devices_lchs_list(size_t*)
    ctypedef void QEMUBootSetHandler(void*, const char*, Error**)
    void qemu_register_boot_set(QEMUBootSetHandler*, void*)
    void qemu_boot_set(const char*, Error**)
    bint defaults_enabled()
    void qemu_init(int, char**)
    bint qemu_exit_preconfig(Error**)
    int qemu_main_loop()
    void qemu_cleanup(int)
    extern QemuOptsList qemu_legacy_drive_opts
    extern QemuOptsList qemu_common_drive_opts
    extern QemuOptsList qemu_drive_opts
    extern QemuOptsList bdrv_runtime_opts
    extern QemuOptsList qemu_chardev_opts
    extern QemuOptsList qemu_device_opts
    extern QemuOptsList qemu_netdev_opts
    extern QemuOptsList qemu_nic_opts
    extern QemuOptsList qemu_net_opts
    extern QemuOptsList qemu_global_opts
    extern QemuOptsList qemu_semihosting_config_opts


