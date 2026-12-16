from libc.stdint cimport uint16_t as uint16_t
from libc.stdint cimport int64_t as int64_t
from libc.stddef cimport size_t as size_t

cdef extern from "hw/core/qdev.h":
    const int DEV_NVECTORS_UNSPECIFIED
    struct _GList:
        pass
    ctypedef _GList GList
    struct _GSList:
        pass
    ctypedef _GSList GSList
    struct _GQueue:
        pass
    ctypedef _GQueue GQueue
    ctypedef struct Error:
        pass
    # ctypedef Error Error
    # ctypedef BusState BusState
    ctypedef struct ObjectClass:
        pass
    # ctypedef ObjectClass ObjectClass
    ctypedef struct Property:
        pass
    # ctypedef Property Property
    ctypedef struct VMStateDescription:
        pass
    # ctypedef VMStateDescription VMStateDescription
    struct IRQState:
        pass
    ctypedef IRQState* qemu_irq
    ctypedef struct Clock:
        pass
    ctypedef struct Object:
        pass
    # ctypedef Object Object
    ctypedef struct ResettableState:
        pass
    # ctypedef ResettableState ResettableState
    ctypedef struct MemReentrancyGuard:
        pass
    # ctypedef MemReentrancyGuard MemReentrancyGuard
    ctypedef struct QDict:
        pass
    # ctypedef QDict QDict
    ctypedef struct QTailQLink:
        pass
    # ctypedef QTailQLink QTailQLink
    # ctypedef BusClass BusClass
    ctypedef struct MonitorHMP:
        pass
    # ctypedef MonitorHMP MonitorHMP
    struct rcu_head:
        pass
    ctypedef struct HotplugHandler:
        pass
    # ctypedef HotplugHandler HotplugHandler
    ctypedef void (*qemu_irq_handler)(void*, int, int)
    # ctypedef DeviceState DeviceState
    # ctypedef DeviceClass DeviceClass
    ctypedef DeviceState* DeviceState_autoptr
    ctypedef GList* DeviceState_listautoptr
    ctypedef GSList* DeviceState_slistautoptr
    ctypedef GQueue* DeviceState_queueautoptr
    void glib_autoptr_clear_DeviceState(DeviceState*)
    void glib_autoptr_cleanup_DeviceState(DeviceState**)
    void glib_autoptr_destroy_DeviceState(void*)
    void glib_listautoptr_cleanup_DeviceState(GList**)
    void glib_slistautoptr_cleanup_DeviceState(GSList**)
    void glib_queueautoptr_cleanup_DeviceState(GQueue**)
    DeviceState* DEVICE(const void*)
    DeviceClass* DEVICE_GET_CLASS(const void*)
    DeviceClass* DEVICE_CLASS(const void*)
    cdef enum DeviceCategory:
        DEVICE_CATEGORY_BRIDGE = 0
        DEVICE_CATEGORY_USB = 1
        DEVICE_CATEGORY_STORAGE = 2
        DEVICE_CATEGORY_NETWORK = 3
        DEVICE_CATEGORY_INPUT = 4
        DEVICE_CATEGORY_DISPLAY = 5
        DEVICE_CATEGORY_SOUND = 6
        DEVICE_CATEGORY_MISC = 7
        DEVICE_CATEGORY_CPU = 8
        DEVICE_CATEGORY_WATCHDOG = 9
        DEVICE_CATEGORY_MAX = 10
    # ctypedef DeviceCategory DeviceCategory
    ctypedef void (*DeviceRealize)(DeviceState*, Error**)
    ctypedef void (*DeviceUnrealize)(DeviceState*)
    ctypedef void (*DeviceReset)(DeviceState*)
    ctypedef void (*BusRealize)(BusState*, Error**)
    ctypedef void (*BusUnrealize)(BusState*)
    ctypedef int (*DeviceSyncConfig)(DeviceState*, Error**)
    ctypedef struct DeviceClass:
        ObjectClass parent_class
        unsigned long categories[1]
        const char* fw_name
        const char* desc
        const Property* props_
        uint16_t props_count_
        bint user_creatable
        bint hotpluggable
        DeviceReset legacy_reset
        DeviceRealize realize
        DeviceUnrealize unrealize
        DeviceSyncConfig sync_config
        const VMStateDescription* vmsd
        const char* bus_type
    # ctypedef NamedGPIOList NamedGPIOList
    ctypedef struct pxdgen_anon_NamedGPIOList_0 "__typeof__(((NamedGPIOList *)0)->node)":
        NamedGPIOList* le_next
        NamedGPIOList** le_prev
    ctypedef struct NamedGPIOList:
        char* name
        qemu_irq* _in "in"
        int num_in
        int num_out
        pxdgen_anon_NamedGPIOList_0 node
    # ctypedef Clock Clock
    # ctypedef NamedClockList NamedClockList
    ctypedef struct pxdgen_anon_NamedClockList_0 "__typeof__(((NamedClockList *)0)->node)":
        NamedClockList* le_next
        NamedClockList** le_prev
    ctypedef struct NamedClockList:
        char* name
        Clock* clock
        bint output
        bint alias
        pxdgen_anon_NamedClockList_0 node
    ctypedef struct NamedGPIOListHead:
        NamedGPIOList* lh_first
    # ctypedef NamedGPIOListHead NamedGPIOListHead
    ctypedef struct NamedClockListHead:
        NamedClockList* lh_first
    # ctypedef NamedClockListHead NamedClockListHead
    ctypedef struct BusStateHead:
        BusState* lh_first
    # ctypedef BusStateHead BusStateHead
    ctypedef struct DeviceState:
        Object parent_obj
        char* id
        char* canonical_path
        bint realized
        bint pending_deleted_event
        int64_t pending_deleted_expires_ms
        int hotplugged
        bint allow_unplug_during_migration
        BusState* parent_bus
        NamedGPIOListHead gpios
        NamedClockListHead clocks
        BusStateHead child_bus
        int num_child_bus
        int instance_id_alias
        int alias_required_for_version
        ResettableState reset
        GSList* unplug_blockers
        MemReentrancyGuard mem_reentrancy_guard
    # ctypedef DeviceListener DeviceListener
    ctypedef union pxdgen_anon_DeviceListener_0 "__typeof__(((DeviceListener *)0)->link)":
        DeviceListener* tqe_next
        QTailQLink tqe_circ
    ctypedef struct DeviceListener:
        void (*realize)(DeviceListener*, DeviceState*)
        void (*unrealize)(DeviceListener*, DeviceState*)
        bint (*hide_device)(DeviceListener*, const QDict*, bint, Error**)
        pxdgen_anon_DeviceListener_0 link
    BusState* BUS(const void*)
    BusClass* BUS_GET_CLASS(const void*)
    BusClass* BUS_CLASS(const void*)
    ctypedef struct BusClass:
        ObjectClass parent_class
        void (*print_dev)(MonitorHMP*, DeviceState*, int)
        char* (*get_dev_path)(DeviceState*)
        char* (*get_fw_dev_path)(DeviceState*)
        bint (*check_address)(BusState*, DeviceState*, Error**)
        BusRealize realize
        BusUnrealize unrealize
        int max_dev
        int automatic_ids
    ctypedef union pxdgen_anon_BusChild_0 "__typeof__(((BusChild *)0)->sibling)":
        BusChild* tqe_next
        QTailQLink tqe_circ
    ctypedef struct BusChild:
        rcu_head rcu
        DeviceState* child
        int index
        pxdgen_anon_BusChild_0 sibling
    # ctypedef BusChild BusChild
    ctypedef union BusChildHead:
        BusChild* tqh_first
        QTailQLink tqh_circ
    # ctypedef BusChildHead BusChildHead
    ctypedef struct BusStateEntry:
        BusState* le_next
        BusState** le_prev
    # ctypedef BusStateEntry BusStateEntry
    ctypedef struct BusState:
        Object obj
        DeviceState* parent
        char* name
        const HotplugHandler* hotplug_handler
        int max_index
        bint realized
        bint full
        int num_children
        BusChildHead children
        BusStateEntry sibling
        ResettableState reset
    DeviceState* qdev_new(const char*)
    DeviceState* qdev_try_new(const char*)
    bint qdev_is_realized(const DeviceState*)
    bint qdev_realize(DeviceState*, BusState*, Error**)
    bint qdev_realize_and_unref(DeviceState*, BusState*, Error**)
    void qdev_unrealize(DeviceState*)
    void qdev_set_legacy_instance_id(DeviceState*, int, int)
    const HotplugHandler* qdev_get_bus_hotplug_handler(DeviceState*)
    const HotplugHandler* qdev_get_machine_hotplug_handler(DeviceState*)
    bint qdev_hotplug_allowed(DeviceState*, BusState*, Error**)
    bint qdev_hotunplug_allowed(DeviceState*, Error**)
    const HotplugHandler* qdev_get_hotplug_handler(DeviceState*)
    void qdev_unplug(DeviceState*, Error**)
    int qdev_sync_config(DeviceState*, Error**)
    void qdev_simple_device_unplug_cb(const HotplugHandler*, DeviceState*, Error**)
    bint qdev_machine_creation_done(Error**)
    bint qdev_machine_modified()
    void qdev_add_unplug_blocker(DeviceState*, Error*)
    void qdev_del_unplug_blocker(DeviceState*, Error*)
    bint qdev_unplug_blocked(DeviceState*, Error**)
    ctypedef enum GpioPolarity:
        GPIO_POLARITY_ACTIVE_LOW = 0
        GPIO_POLARITY_ACTIVE_HIGH = 1
    # ctypedef GpioPolarity GpioPolarity
    qemu_irq qdev_get_gpio_in(DeviceState*, int)
    qemu_irq qdev_get_gpio_in_named(DeviceState*, const char*, int)
    void qdev_connect_gpio_out(DeviceState*, int, qemu_irq)
    void qdev_connect_gpio_out_named(DeviceState*, const char*, int, qemu_irq)
    qemu_irq qdev_get_gpio_out_connector(const DeviceState*, const char*, int)
    qemu_irq qdev_intercept_gpio_out(DeviceState*, qemu_irq, const char*, int)
    BusState* qdev_get_child_bus(DeviceState*, const char*)
    void qdev_init_gpio_in(DeviceState*, qemu_irq_handler, int)
    void qdev_init_gpio_out(DeviceState*, qemu_irq*, int)
    void qdev_init_gpio_out_named(DeviceState*, qemu_irq*, const char*, int)
    void qdev_init_gpio_in_named_with_opaque(DeviceState*, qemu_irq_handler, void*, const char*, int)
    void qdev_init_gpio_in_named(DeviceState*, qemu_irq_handler, const char*, int)
    void qdev_pass_gpios(DeviceState*, DeviceState*, const char*)
    BusState* qdev_get_parent_bus(const DeviceState*)
    DeviceState* qdev_find_recursive(BusState*, const char*)
    ctypedef int qbus_walkerfn(BusState*, void*)
    ctypedef int qdev_walkerfn(DeviceState*, void*)
    void qbus_init(void*, size_t, const char*, DeviceState*, const char*)
    BusState* qbus_new(const char*, DeviceState*, const char*)
    bint qbus_realize(BusState*, Error**)
    void qbus_unrealize(BusState*)
    int qbus_walk_children(BusState*, qdev_walkerfn*, qbus_walkerfn*, qdev_walkerfn*, qbus_walkerfn*, void*)
    int qdev_walk_children(DeviceState*, qdev_walkerfn*, qbus_walkerfn*, qdev_walkerfn*, qbus_walkerfn*, void*)
    void device_cold_reset(DeviceState*)
    void bus_cold_reset(BusState*)
    bint device_is_in_reset(DeviceState*)
    bint bus_is_in_reset(BusState*)
    BusState* sysbus_get_default()
    char* qdev_get_fw_dev_path(DeviceState*)
    char* qdev_get_own_fw_dev_path_from_handler(BusState*, DeviceState*)
    void device_class_set_props_n(DeviceClass*, const Property*, size_t)
    void device_class_set_parent_realize(DeviceClass*, DeviceRealize, DeviceRealize*)
    void device_class_set_legacy_reset(DeviceClass*, DeviceReset)
    void device_class_set_parent_unrealize(DeviceClass*, DeviceUnrealize, DeviceUnrealize*)
    const VMStateDescription* qdev_get_vmsd(DeviceState*)
    const char* qdev_fw_name(DeviceState*)
    void qdev_assert_realized_properly()
    Object* qdev_get_machine()
    void qdev_create_fake_machine()
    Object* machine_get_container(const char*)
    char* qdev_get_human_name(DeviceState*)
    bint qdev_set_parent_bus(DeviceState*, BusState*, Error**)
    extern bint qdev_hot_removed
    char* qdev_get_dev_path(DeviceState*)
    void qbus_set_hotplug_handler(BusState*, Object*)
    void qbus_set_bus_hotplug_handler(BusState*)
    bint qbus_is_hotpluggable(BusState*)
    void qbus_mark_full(BusState*)
    void device_listener_register(DeviceListener*)
    void device_listener_unregister(DeviceListener*)
    bint qdev_should_hide_device(const QDict*, bint, Error**)
    cdef enum MachineInitPhase:
        PHASE_NO_MACHINE = 0
        PHASE_MACHINE_CREATED = 1
        PHASE_ACCEL_CREATED = 2
        PHASE_LATE_BACKENDS_CREATED = 3
        PHASE_MACHINE_INITIALIZED = 4
        PHASE_MACHINE_READY = 5
    # ctypedef MachineInitPhase MachineInitPhase
    bint phase_check(MachineInitPhase)
    void phase_advance(MachineInitPhase)


