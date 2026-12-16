from libc.stddef cimport ptrdiff_t as ptrdiff_t
from libc.stdint cimport uint64_t as uint64_t
from libc.stdint cimport int64_t as int64_t
from libc.stdint cimport uint8_t as uint8_t
from libc.stdint cimport uint16_t as uint16_t
from libc.stdint cimport uint32_t as uint32_t
from libc.stdint cimport int32_t as int32_t

cdef extern from "hw/core/qdev-properties.h":
    # ctypedef PropertyInfo PropertyInfo
    ctypedef struct QAPITypeInfo:
        pass
    # ctypedef QAPITypeInfo QAPITypeInfo
    ctypedef struct Object:
        pass
    # ctypedef Object Object
    # ctypedef Property Property
    ctypedef struct ObjectProperty:
        pass
    # ctypedef ObjectProperty ObjectProperty
    ctypedef struct ObjectClass:
        pass
    # ctypedef ObjectClass ObjectClass
    ctypedef struct Visitor:
        pass
    # ctypedef Visitor Visitor
    ctypedef struct Error:
        pass
    # ctypedef Error Error
    ctypedef void ObjectPropertyAccessor(Object*, Visitor*, const char*, void*, Error**)
    ctypedef void ObjectPropertyRelease(Object*, const char*, void*)
    ctypedef struct DeviceState:
        pass
    # ctypedef DeviceState DeviceState
    ctypedef struct BlockBackend:
        pass
    # ctypedef BlockBackend BlockBackend
    ctypedef struct Chardev:
        pass
    # ctypedef Chardev Chardev
    ctypedef struct NetClientState:
        pass
    # ctypedef NetClientState NetClientState
    ctypedef struct QList:
        pass
    # ctypedef QList QList
    ctypedef struct GlobalProperty:
        pass
    # ctypedef GlobalProperty GlobalProperty
    ctypedef union pxdgen_anon_Property_0 "__typeof__(((Property *)0)->defval)":
        int64_t i
        uint64_t u
    ctypedef struct Property:
        const char* name
        const PropertyInfo* info
        ptrdiff_t offset
        const char* link_type
        uint64_t bitmask
        pxdgen_anon_Property_0 defval
        const PropertyInfo* arrayinfo
        int arrayoffset
        int arrayfieldsize
        uint8_t bitnr
        bint set_default
    ctypedef struct PropertyInfo:
        const char* _type "type"
        const char* description
        const QAPITypeInfo* qapi_type
        bint realized_set_allowed
        char* (*print)(Object*, const Property*)
        void (*set_default_value)(ObjectProperty*, const Property*)
        ObjectProperty* (*create)(ObjectClass*, const char*, const Property*)
        ObjectPropertyAccessor* get
        ObjectPropertyAccessor* set
        ObjectPropertyRelease* release
    ctypedef struct OnOffAutoBit64:
        uint64_t on_bits
        uint64_t auto_bits
    # ctypedef OnOffAutoBit64 OnOffAutoBit64
    extern const PropertyInfo qdev_prop_bit
    extern const PropertyInfo qdev_prop_bit64
    extern const PropertyInfo qdev_prop_on_off_auto_bit64
    extern const PropertyInfo qdev_prop_bool
    extern const PropertyInfo qdev_prop_uint8
    extern const PropertyInfo qdev_prop_uint16
    extern const PropertyInfo qdev_prop_uint32
    extern const PropertyInfo qdev_prop_usize
    extern const PropertyInfo qdev_prop_int32
    extern const PropertyInfo qdev_prop_uint64
    extern const PropertyInfo qdev_prop_uint64_checkmask
    extern const PropertyInfo qdev_prop_int64
    extern const PropertyInfo qdev_prop_size
    extern const PropertyInfo qdev_prop_string
    extern const PropertyInfo qdev_prop_on_off_auto
    extern const PropertyInfo qdev_prop_size32
    extern const PropertyInfo qdev_prop_array
    extern const PropertyInfo qdev_prop_link
    bint qdev_prop_set_drive_err(DeviceState*, const char*, BlockBackend*, Error**)
    void qdev_prop_set_bit(DeviceState*, const char*, bint)
    void qdev_prop_set_uint8(DeviceState*, const char*, uint8_t)
    void qdev_prop_set_uint16(DeviceState*, const char*, uint16_t)
    void qdev_prop_set_uint32(DeviceState*, const char*, uint32_t)
    void qdev_prop_set_int32(DeviceState*, const char*, int32_t)
    void qdev_prop_set_uint64(DeviceState*, const char*, uint64_t)
    void qdev_prop_set_string(DeviceState*, const char*, const char*)
    void qdev_prop_set_chr(DeviceState*, const char*, Chardev*)
    void qdev_prop_set_netdev(DeviceState*, const char*, NetClientState*)
    void qdev_prop_set_drive(DeviceState*, const char*, BlockBackend*)
    void qdev_prop_set_macaddr(DeviceState*, const char*, const uint8_t*)
    void qdev_prop_set_enum(DeviceState*, const char*, int)
    void qdev_prop_set_array(DeviceState*, const char*, QList*)
    void qlist_append_link(QList*, Object*)
    void* object_field_prop_ptr(Object*, const Property*)
    void qdev_prop_register_global(GlobalProperty*)
    const GlobalProperty* qdev_find_global_prop(Object*, const char*)
    int qdev_prop_check_globals()
    void qdev_prop_set_globals(DeviceState*)
    void error_set_from_qdev_prop_error(Error**, int, Object*, const char*, const char*)
    void qdev_property_add_static(DeviceState*, const Property*)
    void qdev_alias_all_properties(DeviceState*, Object*)
    void qdev_prop_set_after_realize(DeviceState*, const char*, Error**)
    void qdev_prop_allow_set_link_before_realize(const Object*, const char*, Object*, Error**)


