from libc.stdint cimport uint16_t as uint16_t
from libc.stdint cimport uint8_t as uint8_t

cdef extern from "chardev/char.h":
    ctypedef struct CharFrontend:
        pass
    ctypedef struct Object:
        pass
    # ctypedef Object Object
    ctypedef struct QemuMutex:
        pass
    # ctypedef QemuMutex QemuMutex
    ctypedef struct _GSource:
        pass
    ctypedef _GSource GSource
    ctypedef struct _GMainContext:
        pass
    ctypedef _GMainContext GMainContext
    # ctypedef Chardev Chardev
    ctypedef struct QemuOpts:
        pass
    # ctypedef QemuOpts QemuOpts
    ctypedef struct Error:
        pass
    # ctypedef Error Error
    ctypedef struct ChardevCommon:
        pass
    # ctypedef ChardevCommon ChardevCommon
    ctypedef struct ChardevBackend:
        pass
    # ctypedef ChardevBackend ChardevBackend
    ctypedef struct _GList:
        pass
    ctypedef _GList GList
    ctypedef struct _GSList:
        pass
    ctypedef _GSList GSList
    ctypedef struct _GQueue:
        pass
    ctypedef _GQueue GQueue
    ctypedef struct ObjectClass:
        pass
    # ctypedef ObjectClass ObjectClass
    cdef enum GIOCondition:
        pass
    # ctypedef GIOCondition GIOCondition
    ctypedef unsigned int guint
    ctypedef int gint
    ctypedef gint gboolean
    ctypedef void* gpointer
    ctypedef gboolean (*GSourceFunc)(gpointer)
    # ctypedef CharFrontend CharFrontend
    cdef enum QEMUChrEvent:
        CHR_EVENT_BREAK = 0
        CHR_EVENT_OPENED = 1
        CHR_EVENT_MUX_IN = 2
        CHR_EVENT_MUX_OUT = 3
        CHR_EVENT_RESIZE = 4
        CHR_EVENT_CLOSED = 5
    # ctypedef QEMUChrEvent QEMUChrEvent
    cdef enum ChardevFeature:
        QEMU_CHAR_FEATURE_RECONNECTABLE = 0
        QEMU_CHAR_FEATURE_FD_PASS = 1
        QEMU_CHAR_FEATURE_REPLAY = 2
        QEMU_CHAR_FEATURE_GCONTEXT = 3
        QEMU_CHAR_FEATURE_LAST = 4
    # ctypedef ChardevFeature ChardevFeature
    ctypedef struct Chardev:
        Object parent_obj
        QemuMutex chr_write_lock
        CharFrontend* fe
        char* label
        int logfd
        bint logtimestamp
        bint log_line_start
        int be_open
        uint16_t cols
        uint16_t rows
        bint handover_yank_instance
        GSource* gsource
        GMainContext* gcontext
        unsigned long features[1]
    Chardev* qemu_chr_new_from_opts(QemuOpts*, GMainContext*, Error**)
    void qemu_chr_parse_common(QemuOpts*, ChardevCommon*)
    ChardevBackend* qemu_chr_parse_opts(QemuOpts*, Error**)
    Chardev* qemu_chr_new(const char*, const char*, GMainContext*)
    Chardev* qemu_chr_new_mux_mon(const char*, const char*, GMainContext*)
    void qemu_chr_change(QemuOpts*, Error**)
    void qemu_chr_cleanup()
    Chardev* qemu_chr_new_noreplay(const char*, const char*, bint, GMainContext*)
    int qemu_chr_be_can_write(Chardev*)
    void qemu_chr_be_write(Chardev*, uint8_t*, int)
    void qemu_chr_be_write_impl(Chardev*, uint8_t*, int)
    void qemu_chr_be_update_read_handlers(Chardev*, GMainContext*)
    void qemu_chr_be_event(Chardev*, QEMUChrEvent)
    int qemu_chr_add_client(Chardev*, int)
    Chardev* qemu_chr_find(const char*)
    bint qemu_chr_has_feature(Chardev*, ChardevFeature)
    void qemu_chr_set_feature(Chardev*, ChardevFeature)
    QemuOpts* qemu_chr_parse_compat(const char*, const char*, bint)
    int qemu_chr_write(Chardev*, uint8_t*, int, bint)
    int qemu_chr_wait_connected(Chardev*, Error**)
    void qemu_chr_resize(Chardev*, uint16_t, uint16_t)
    # ctypedef Chardev Chardev
    # ctypedef ChardevClass ChardevClass
    ctypedef Chardev* Chardev_autoptr
    ctypedef GList* Chardev_listautoptr
    ctypedef GSList* Chardev_slistautoptr
    ctypedef GQueue* Chardev_queueautoptr
    void glib_autoptr_clear_Chardev(Chardev*)
    void glib_autoptr_cleanup_Chardev(Chardev**)
    void glib_autoptr_destroy_Chardev(void*)
    void glib_listautoptr_cleanup_Chardev(GList**)
    void glib_slistautoptr_cleanup_Chardev(GSList**)
    void glib_queueautoptr_cleanup_Chardev(GQueue**)
    Chardev* CHARDEV(const void*)
    ChardevClass* CHARDEV_GET_CLASS(const void*)
    ChardevClass* CHARDEV_CLASS(const void*)
    ctypedef struct ChardevClass:
        ObjectClass parent_class
        bint internal
        bint supports_yank
        bint supports_size_opts
        bint supports_encoding_opts
        void (*chr_parse)(QemuOpts*, ChardevBackend*, Error**)
        bint (*chr_open)(Chardev*, ChardevBackend*, Error**)
        int (*chr_write)(Chardev*, uint8_t*, int)
        int (*chr_sync_read)(Chardev*, uint8_t*, int)
        GSource* (*chr_add_watch)(Chardev*, GIOCondition)
        void (*chr_update_read_handler)(Chardev*)
        int (*chr_ioctl)(Chardev*, int, void*)
        int (*chr_get_msgfds)(Chardev*, int*, int)
        int (*chr_set_msgfds)(Chardev*, int*, int)
        int (*chr_add_client)(Chardev*, int)
        int (*chr_wait_connected)(Chardev*, Error**)
        void (*chr_disconnect)(Chardev*)
        void (*chr_accept_input)(Chardev*)
        void (*chr_set_echo)(Chardev*, bint)
        void (*chr_set_fe_open)(Chardev*, int)
        void (*chr_be_event)(Chardev*, QEMUChrEvent)
        void (*chr_listener_cleanup)(Chardev*)
        char* (*chr_get_pty_name)(Chardev*)
        char* (*chr_get_filename)(Chardev*)
    Chardev* qemu_chardev_new(const char*, const char*, ChardevBackend*, GMainContext*, Error**)
    extern int term_escape_char
    GSource* qemu_chr_timeout_add_ms(Chardev*, guint, GSourceFunc, void*)
    void suspend_mux_open()
    void resume_mux_open()
    char* qemu_chr_get_pty_name(Chardev*)
    char* qemu_chr_get_filename(Chardev*)
    void chardev_vc_add_encoding_prop(ObjectClass*, int (*)(Object*, Error**), void (*)(Object*, int, Error**))


