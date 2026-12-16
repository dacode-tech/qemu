from libc.stdint cimport uint32_t as uint32_t
from libc.stddef cimport size_t as size_t
from libc.stdint cimport int64_t as int64_t
from libc.stdint cimport uint64_t as uint64_t
from libc.stddef cimport ptrdiff_t as ptrdiff_t
from libc.stdint cimport uint8_t as uint8_t
from libc.stdint cimport uint16_t as uint16_t

cdef extern from "qom/object.h":
    struct TypeImpl:
        pass
    # ctypedef Object Object
    ctypedef struct Visitor:
        pass
    # ctypedef Visitor Visitor
    ctypedef struct Error:
        pass
    # ctypedef Error Error
    ctypedef struct QAPITypeInfo:
        pass
    # ctypedef QAPITypeInfo QAPITypeInfo
    ctypedef struct QObject:
        pass
    # ctypedef QObject QObject
    struct _GSList:
        pass
    ctypedef _GSList GSList
    struct _GHashTable:
        pass
    ctypedef _GHashTable GHashTable
    # ctypedef ObjectClass ObjectClass
    ctypedef void* __builtin_va_list
    ctypedef void* __gnuc_va_list
    ctypedef __gnuc_va_list va_list
    ctypedef struct QDict:
        pass
    # ctypedef QDict QDict
    struct _GHashTableIter:
        pass
    ctypedef _GHashTableIter GHashTableIter
    struct _GList:
        pass
    ctypedef _GList GList
    struct _GQueue:
        pass
    ctypedef _GQueue GQueue
    ctypedef TypeImpl* Type
    # ctypedef TypeInfo TypeInfo
    # ctypedef InterfaceClass InterfaceClass
    # ctypedef InterfaceInfo InterfaceInfo
    # ctypedef ObjectProperty ObjectProperty
    ctypedef void ObjectPropertyAccessor(Object*, Visitor*, const char*, void*, Error**)
    ctypedef Object* ObjectPropertyResolve(Object*, void*, const char*)
    ctypedef void ObjectPropertyRelease(Object*, const char*, void*)
    ctypedef void ObjectPropertyInit(Object*, ObjectProperty*)
    ctypedef struct ObjectProperty:
        char* name
        char* _type "type"
        char* description
        const QAPITypeInfo* qapi_type
        ObjectPropertyAccessor* get
        ObjectPropertyAccessor* set
        ObjectPropertyResolve* resolve
        ObjectPropertyRelease* release
        ObjectPropertyInit* init
        void* opaque
        QObject* defval
    ctypedef void ObjectUnparent(Object*)
    ctypedef void ObjectFree(void*)
    ctypedef struct ObjectClass:
        Type _type "type"
        GSList* interfaces
        const char* object_cast_cache[4]
        const char* class_cast_cache[4]
        ObjectUnparent* unparent
        GHashTable* properties
    ctypedef struct Object:
        ObjectClass* _class "class"
        ObjectFree* free
        GHashTable* properties
        uint32_t ref
        Object* parent
    ctypedef struct TypeInfo:
        const char* name
        const char* parent
        size_t instance_size
        size_t instance_align
        void (*instance_init)(Object*)
        void (*instance_post_init)(Object*)
        void (*instance_finalize)(Object*)
        bint abstract
        bint secure
        size_t class_size
        void (*class_init)(ObjectClass*, const void*)
        void (*class_base_init)(ObjectClass*, const void*)
        const void* class_data
        bint (*is_available)()
        const InterfaceInfo* interfaces
    ctypedef struct InterfaceInfo:
        const char* _type "type"
    ctypedef struct InterfaceClass:
        ObjectClass parent_class
        Type interface_type
    Object* object_new_with_class(ObjectClass*)
    Object* object_new(const char*)
    Object* object_new_with_props(const char*, Object*, const char*, Error**, ...)
    Object* object_new_with_propv(const char*, Object*, const char*, va_list, Error**)
    Object* object_new_with_props_from_qdict(const char*, Object*, const char*, const QDict*, Visitor*, Error**)
    Object* object_new_with_props_parentless(const char*, Error**, ...)
    Object* object_new_with_propv_parentless(const char*, va_list, Error**)
    Object* object_new_with_props_from_qdict_parentless(const char*, const QDict*, Visitor*, Error**)
    bint object_set_props(Object*, Error**, ...)
    bint object_set_propv(Object*, va_list, Error**)
    bint object_set_props_from_qdict(Object*, const QDict*, Visitor*, Error**)
    bint object_set_props_from_keyval(Object*, const QDict*, bint, Error**)
    void object_initialize(void*, size_t, const char*)
    bint object_initialize_child_with_props(Object*, const char*, void*, size_t, const char*, Error**, ...)
    bint object_initialize_child_with_propsv(Object*, const char*, void*, size_t, const char*, Error**, va_list)
    void object_initialize_child_internal(Object*, const char*, void*, size_t, const char*)
    Object* object_dynamic_cast(Object*, const char*)
    Object* object_dynamic_cast_assert(Object*, const char*, const char*, int, const char*)
    ObjectClass* object_get_class(Object*)
    const char* object_get_typename(const Object*)
    Type type_register_static(const TypeInfo*)
    void type_register_static_array(const TypeInfo*, int)
    bint type_print_class_properties(const char*)
    ObjectClass* object_class_dynamic_cast_assert(ObjectClass*, const char*, const char*, int, const char*)
    ObjectClass* object_class_dynamic_cast(ObjectClass*, const char*)
    ObjectClass* object_class_get_parent(ObjectClass*)
    const char* object_class_get_name(ObjectClass*)
    bint object_class_is_abstract(ObjectClass*)
    bint object_class_is_secure(ObjectClass*)
    ObjectClass* object_class_by_name(const char*)
    ObjectClass* module_object_class_by_name(const char*)
    void object_class_foreach(void (*)(ObjectClass*, void*), const char*, bint, void*)
    GSList* object_class_get_list(const char*, bint)
    GSList* object_class_get_list_sorted(const char*, bint)
    Object* object_ref(void*)
    void object_unref(void*)
    ObjectProperty* object_property_try_add(Object*, const char*, const char*, const QAPITypeInfo*, ObjectPropertyAccessor*, ObjectPropertyAccessor*, ObjectPropertyRelease*, void*, Error**)
    ObjectProperty* object_property_add(Object*, const char*, const char*, const QAPITypeInfo*, ObjectPropertyAccessor*, ObjectPropertyAccessor*, ObjectPropertyRelease*, void*)
    void object_property_del(Object*, const char*)
    ObjectProperty* object_class_property_add(ObjectClass*, const char*, const char*, const QAPITypeInfo*, ObjectPropertyAccessor*, ObjectPropertyAccessor*, ObjectPropertyRelease*, void*)
    void object_property_set_default_bool(ObjectProperty*, bint)
    void object_property_set_default_str(ObjectProperty*, const char*)
    void object_property_set_default_list(ObjectProperty*)
    void object_property_set_default_int(ObjectProperty*, int64_t)
    void object_property_set_default_uint(ObjectProperty*, uint64_t)
    ObjectProperty* object_property_find(Object*, const char*)
    ObjectProperty* object_property_find_err(Object*, const char*, Error**)
    ObjectProperty* object_class_property_find(ObjectClass*, const char*)
    ObjectProperty* object_class_property_find_err(ObjectClass*, const char*, Error**)
    ctypedef struct ObjectPropertyIterator:
        ObjectClass* nextclass
        GHashTableIter iter
    # ctypedef ObjectPropertyIterator ObjectPropertyIterator
    void object_property_iter_init(ObjectPropertyIterator*, Object*)
    void object_class_property_iter_init(ObjectPropertyIterator*, ObjectClass*)
    ObjectProperty* object_property_iter_next(ObjectPropertyIterator*)
    void object_unparent(Object*)
    bint object_property_get(Object*, const char*, Visitor*, Error**)
    bint object_property_set_str(Object*, const char*, const char*, Error**)
    char* object_property_get_str(Object*, const char*, Error**)
    bint object_property_set_link(Object*, const char*, Object*, Error**)
    Object* object_property_get_link(Object*, const char*, Error**)
    bint object_property_set_bool(Object*, const char*, bint, Error**)
    bint object_property_get_bool(Object*, const char*, Error**)
    bint object_property_set_int(Object*, const char*, int64_t, Error**)
    int64_t object_property_get_int(Object*, const char*, Error**)
    bint object_property_set_uint(Object*, const char*, uint64_t, Error**)
    uint64_t object_property_get_uint(Object*, const char*, Error**)
    int object_property_get_enum(Object*, const char*, const QAPITypeInfo*, Error**)
    bint object_property_set(Object*, const char*, Visitor*, Error**)
    bint object_property_parse(Object*, const char*, const char*, Error**)
    char* object_property_print(Object*, const char*, bint, Error**)
    const char* object_property_get_type(Object*, const char*, Error**)
    Object* object_get_root()
    Object* object_get_container(const char*)
    Object* object_get_objects_root()
    Object* object_get_internal_root()
    const char* object_get_canonical_path_component(const Object*)
    char* object_get_canonical_path(const Object*)
    Object* object_resolve_path(const char*, bint*)
    Object* object_resolve_path_type(const char*, const char*, bint*)
    Object* object_resolve_type_unambiguous(const char*, Error**)
    Object* object_resolve_path_at(Object*, const char*)
    Object* object_resolve_path_component(Object*, const char*)
    ObjectProperty* object_property_try_add_child(Object*, const char*, Object*, Error**)
    ObjectProperty* object_property_add_child(Object*, const char*, Object*)
    ctypedef enum ObjectPropertyLinkFlags:
        OBJ_PROP_LINK_STRONG = 1
        OBJ_PROP_LINK_DIRECT = 2
        OBJ_PROP_LINK_CLASS = 4
    # ctypedef ObjectPropertyLinkFlags ObjectPropertyLinkFlags
    void object_property_allow_set_link(const Object*, const char*, Object*, Error**)
    ObjectProperty* object_property_add_link(Object*, const char*, const char*, Object**, void (*)(const Object*, const char*, Object*, Error**), ObjectPropertyLinkFlags)
    ObjectProperty* object_class_property_add_link(ObjectClass*, const char*, const char*, ptrdiff_t, void (*)(const Object*, const char*, Object*, Error**), ObjectPropertyLinkFlags)
    Object* object_resolve_and_typecheck(const char*, const char*, const char*, Error**)
    ObjectProperty* object_property_add_str(Object*, const char*, char* (*)(Object*, Error**), void (*)(Object*, const char*, Error**))
    ObjectProperty* object_class_property_add_str(ObjectClass*, const char*, char* (*)(Object*, Error**), void (*)(Object*, const char*, Error**))
    ObjectProperty* object_property_add_bool(Object*, const char*, bint (*)(Object*, Error**), void (*)(Object*, bint, Error**))
    ObjectProperty* object_class_property_add_bool(ObjectClass*, const char*, bint (*)(Object*, Error**), void (*)(Object*, bint, Error**))
    ObjectProperty* object_property_add_enum(Object*, const char*, const char*, const QAPITypeInfo*, int (*)(Object*, Error**), void (*)(Object*, int, Error**))
    ObjectProperty* object_class_property_add_enum(ObjectClass*, const char*, const char*, const QAPITypeInfo*, int (*)(Object*, Error**), void (*)(Object*, int, Error**))
    ctypedef enum ObjectPropertyFlags:
        OBJ_PROP_FLAG_READ = 1
        OBJ_PROP_FLAG_WRITE = 2
        OBJ_PROP_FLAG_READWRITE = 3
    # ctypedef ObjectPropertyFlags ObjectPropertyFlags
    ObjectProperty* object_class_property_add_bool_ptr(ObjectClass*, const char*, ptrdiff_t, ObjectPropertyFlags)
    ObjectProperty* object_property_add_uint8_ptr(Object*, const char*, const uint8_t*, ObjectPropertyFlags)
    ObjectProperty* object_class_property_add_uint8_ptr(ObjectClass*, const char*, ptrdiff_t, ObjectPropertyFlags)
    ObjectProperty* object_class_static_property_add_uint8_ptr(ObjectClass*, const char*, const uint8_t*, ObjectPropertyFlags)
    ObjectProperty* object_property_add_uint16_ptr(Object*, const char*, const uint16_t*, ObjectPropertyFlags)
    ObjectProperty* object_class_property_add_uint16_ptr(ObjectClass*, const char*, ptrdiff_t, ObjectPropertyFlags)
    ObjectProperty* object_class_static_property_add_uint16_ptr(ObjectClass*, const char*, const uint16_t*, ObjectPropertyFlags)
    ObjectProperty* object_property_add_uint32_ptr(Object*, const char*, const uint32_t*, ObjectPropertyFlags)
    ObjectProperty* object_class_property_add_uint32_ptr(ObjectClass*, const char*, ptrdiff_t, ObjectPropertyFlags)
    ObjectProperty* object_class_static_property_add_uint32_ptr(ObjectClass*, const char*, const uint32_t*, ObjectPropertyFlags)
    ObjectProperty* object_property_add_uint64_ptr(Object*, const char*, const uint64_t*, ObjectPropertyFlags)
    ObjectProperty* object_class_property_add_uint64_ptr(ObjectClass*, const char*, ptrdiff_t, ObjectPropertyFlags)
    ObjectProperty* object_class_static_property_add_uint64_ptr(ObjectClass*, const char*, const uint64_t*, ObjectPropertyFlags)
    ctypedef enum ObjectPropertyAliasFlags:
        OBJ_PROP_ALIAS_CLASS = 1
    # ctypedef ObjectPropertyAliasFlags ObjectPropertyAliasFlags
    ObjectProperty* object_property_add_alias(Object*, const char*, Object*, const char*)
    ObjectProperty* object_class_property_add_alias(ObjectClass*, const char*, ptrdiff_t, const char*, const char*)
    void object_property_set_alias(Object*, const char*, Object*)
    ObjectProperty* object_property_add_const_link(Object*, const char*, Object*)
    void object_property_set_description(Object*, const char*, const char*)
    void object_class_property_set_description(ObjectClass*, const char*, const char*)
    int object_child_foreach(Object*, int (*)(Object*, void*), void*)
    int object_child_foreach_recursive(Object*, int (*)(Object*, void*), void*)
    Object* object_property_add_new_container(Object*, const char*)
    char* object_property_help(const char*, const char*, QObject*, const char*)
    bint object_class_check_security(ObjectClass*, Error**)
    ctypedef Object* Object_autoptr
    ctypedef GList* Object_listautoptr
    ctypedef GSList* Object_slistautoptr
    ctypedef GQueue* Object_queueautoptr
    void glib_autoptr_clear_Object(Object*)
    void glib_autoptr_cleanup_Object(Object**)
    void glib_autoptr_destroy_Object(void*)
    void glib_listautoptr_cleanup_Object(GList**)
    void glib_slistautoptr_cleanup_Object(GSList**)
    void glib_queueautoptr_cleanup_Object(GQueue**)


