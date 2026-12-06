
cdef extern from "qemu/typedefs.h":
    ctypedef struct AccelCPUState:
        pass
    ctypedef struct AccelOpsClass:
        pass
    ctypedef struct AccelState:
        pass
    ctypedef struct AddressSpace:
        pass
    ctypedef struct AioContext:
        pass
    ctypedef struct Aml:
        pass
    ctypedef struct ArchCPU:
        pass
    ctypedef struct ArchDumpInfo:
        pass
    ctypedef struct BdrvDirtyBitmap:
        pass
    ctypedef struct BdrvDirtyBitmapIter:
        pass
    ctypedef struct BlockBackend:
        pass
    ctypedef struct BlockBackendRootState:
        pass
    ctypedef struct BlockDriverState:
        pass
    ctypedef struct BusClass:
        pass
    ctypedef struct BusState:
        pass
    ctypedef struct Chardev:
        pass
    ctypedef struct Clock:
        pass
    ctypedef struct ConfidentialGuestSupport:
        pass
    ctypedef struct CPUArchState:
        pass
    ctypedef struct CPUPluginState:
        pass
    ctypedef struct CPUState:
        pass
    ctypedef struct CPUTLBEntryFull:
        pass
    ctypedef struct DeviceState:
        pass
    ctypedef struct DirtyBitmapSnapshot:
        pass
    ctypedef struct DisasContextBase:
        pass
    ctypedef struct DisplayChangeListener:
        pass
    ctypedef struct DriveInfo:
        pass
    ctypedef struct DumpState:
        pass
    ctypedef struct Error:
        pass
    ctypedef struct EventNotifier:
        pass
    ctypedef struct FlatView:
        pass
    ctypedef struct FWCfgState:
        pass
    ctypedef struct GuestPhysBlockList:
        pass
    ctypedef struct HostMemoryBackend:
        pass
    ctypedef struct I2CBus:
        pass
    ctypedef struct I2SCodec:
        pass
    ctypedef struct IgvmCfg:
        pass
    ctypedef struct IOMMUMemoryRegion:
        pass
    ctypedef struct ISABus:
        pass
    ctypedef struct ISADevice:
        pass
    ctypedef struct IsaDma:
        pass
    ctypedef struct JSONWriter:
        pass
    ctypedef struct MACAddr:
        pass
    ctypedef struct MachineClass:
        pass
    ctypedef struct MachineState:
        pass
    ctypedef struct MemoryListener:
        pass
    ctypedef struct MemoryMappingList:
        pass
    ctypedef struct MemoryRegion:
        pass
    ctypedef struct MemoryRegionCache:
        pass
    ctypedef struct MemoryRegionSection:
        pass
    ctypedef struct MigrationIncomingState:
        pass
    ctypedef struct MigrationState:
        pass
    ctypedef struct Monitor:
        pass
    ctypedef struct MonitorDef:
        pass
    ctypedef struct MSIMessage:
        pass
    ctypedef struct NetClientState:
        pass
    ctypedef struct NetFilterState:
        pass
    ctypedef struct NICInfo:
        pass
    ctypedef struct Object:
        pass
    ctypedef struct ObjectClass:
        pass
    ctypedef struct PCIBridge:
        pass
    ctypedef struct PCIBus:
        pass
    ctypedef struct PCIDevice:
        pass
    ctypedef struct PCIEPort:
        pass
    ctypedef struct PCIESlot:
        pass
    ctypedef struct PCIExpressDevice:
        pass
    ctypedef struct PCIExpressHost:
        pass
    ctypedef struct PCIHostDeviceAddress:
        pass
    ctypedef struct PCIHostState:
        pass
    ctypedef struct Property:
        pass
    ctypedef struct PropertyInfo:
        pass
    ctypedef struct QBool:
        pass
    ctypedef struct QDict:
        pass
    ctypedef struct QEMUBH:
        pass
    ctypedef struct QemuConsole:
        pass
    ctypedef struct QemuInputEvent:
        pass
    ctypedef struct QEMUCursor:
        pass
    ctypedef struct QEMUFile:
        pass
    ctypedef struct QemuMutex:
        pass
    ctypedef struct QemuOpts:
        pass
    ctypedef struct QemuOptsList:
        pass
    ctypedef struct QEMUSGList:
        pass
    ctypedef struct QemuSpin:
        pass
    ctypedef struct QEMUTimer:
        pass
    ctypedef struct QEMUTimerListGroup:
        pass
    ctypedef struct QList:
        pass
    ctypedef struct QNull:
        pass
    ctypedef struct QNum:
        pass
    ctypedef struct QObject:
        pass
    ctypedef struct QString:
        pass
    ctypedef struct RAMBlock:
        pass
    ctypedef struct Range:
        pass
    ctypedef struct ReservedRegion:
        pass
    ctypedef struct SaveCompletePrecopyThreadData:
        pass
    ctypedef struct SHPCDevice:
        pass
    ctypedef struct SSIBus:
        pass
    ctypedef struct TCGCPUOps:
        pass
    ctypedef struct TCGHelperInfo:
        pass
    ctypedef struct TaskState:
        pass
    ctypedef struct TranslationBlock:
        pass
    ctypedef struct VirtIODevice:
        pass
    ctypedef struct Visitor:
        pass
    ctypedef struct VMChangeStateEntry:
        pass
    ctypedef struct VMStateDescription:
        pass
    ctypedef struct IRQState:
        pass
    # ctypedef AccelCPUState AccelCPUState
    # ctypedef AccelOpsClass AccelOpsClass
    # ctypedef AccelState AccelState
    # ctypedef AddressSpace AddressSpace
    # ctypedef AioContext AioContext
    # ctypedef Aml Aml
    # ctypedef ArchCPU ArchCPU
    # ctypedef ArchDumpInfo ArchDumpInfo
    # ctypedef BdrvDirtyBitmap BdrvDirtyBitmap
    # ctypedef BdrvDirtyBitmapIter BdrvDirtyBitmapIter
    # ctypedef BlockBackend BlockBackend
    # ctypedef BlockBackendRootState BlockBackendRootState
    # ctypedef BlockDriverState BlockDriverState
    # ctypedef BusClass BusClass
    # ctypedef BusState BusState
    # ctypedef Chardev Chardev
    # ctypedef Clock Clock
    # ctypedef ConfidentialGuestSupport ConfidentialGuestSupport
    # ctypedef CPUArchState CPUArchState
    # ctypedef CPUPluginState CPUPluginState
    # ctypedef CPUState CPUState
    # ctypedef CPUTLBEntryFull CPUTLBEntryFull
    # ctypedef DeviceState DeviceState
    # ctypedef DirtyBitmapSnapshot DirtyBitmapSnapshot
    # ctypedef DisasContextBase DisasContextBase
    # ctypedef DisplayChangeListener DisplayChangeListener
    # ctypedef DriveInfo DriveInfo
    # ctypedef DumpState DumpState
    # ctypedef Error Error
    # ctypedef EventNotifier EventNotifier
    # ctypedef FlatView FlatView
    # ctypedef FWCfgState FWCfgState
    # ctypedef GuestPhysBlockList GuestPhysBlockList
    # ctypedef HostMemoryBackend HostMemoryBackend
    # ctypedef I2CBus I2CBus
    # ctypedef I2SCodec I2SCodec
    # ctypedef IgvmCfg IgvmCfg
    # ctypedef IOMMUMemoryRegion IOMMUMemoryRegion
    # ctypedef ISABus ISABus
    # ctypedef ISADevice ISADevice
    # ctypedef IsaDma IsaDma
    # ctypedef JSONWriter JSONWriter
    # ctypedef MACAddr MACAddr
    # ctypedef MachineClass MachineClass
    # ctypedef MachineState MachineState
    # ctypedef MemoryListener MemoryListener
    # ctypedef MemoryMappingList MemoryMappingList
    # ctypedef MemoryRegion MemoryRegion
    # ctypedef MemoryRegionCache MemoryRegionCache
    # ctypedef MemoryRegionSection MemoryRegionSection
    # ctypedef MigrationIncomingState MigrationIncomingState
    # ctypedef MigrationState MigrationState
    # ctypedef Monitor Monitor
    # ctypedef MonitorDef MonitorDef
    # ctypedef MSIMessage MSIMessage
    # ctypedef NetClientState NetClientState
    # ctypedef NetFilterState NetFilterState
    # ctypedef NICInfo NICInfo
    # ctypedef Object Object
    # ctypedef ObjectClass ObjectClass
    # ctypedef PCIBridge PCIBridge
    # ctypedef PCIBus PCIBus
    # ctypedef PCIDevice PCIDevice
    # ctypedef PCIEPort PCIEPort
    # ctypedef PCIESlot PCIESlot
    # ctypedef PCIExpressDevice PCIExpressDevice
    # ctypedef PCIExpressHost PCIExpressHost
    # ctypedef PCIHostDeviceAddress PCIHostDeviceAddress
    # ctypedef PCIHostState PCIHostState
    # ctypedef Property Property
    # ctypedef PropertyInfo PropertyInfo
    # ctypedef QBool QBool
    # ctypedef QDict QDict
    # ctypedef QEMUBH QEMUBH
    # ctypedef QemuConsole QemuConsole
    # ctypedef QemuInputEvent QemuInputEvent
    # ctypedef QEMUCursor QEMUCursor
    # ctypedef QEMUFile QEMUFile
    # ctypedef QemuMutex QemuMutex
    # ctypedef QemuOpts QemuOpts
    # ctypedef QemuOptsList QemuOptsList
    # ctypedef QEMUSGList QEMUSGList
    # ctypedef QemuSpin QemuSpin
    # ctypedef QEMUTimer QEMUTimer
    # ctypedef QEMUTimerListGroup QEMUTimerListGroup
    # ctypedef QList QList
    # ctypedef QNull QNull
    # ctypedef QNum QNum
    # ctypedef QObject QObject
    # ctypedef QString QString
    # ctypedef RAMBlock RAMBlock
    # ctypedef Range Range
    # ctypedef ReservedRegion ReservedRegion
    # ctypedef SaveCompletePrecopyThreadData SaveCompletePrecopyThreadData
    # ctypedef SHPCDevice SHPCDevice
    # ctypedef SSIBus SSIBus
    # ctypedef TCGCPUOps TCGCPUOps
    # ctypedef TCGHelperInfo TCGHelperInfo
    # ctypedef TaskState TaskState
    # ctypedef TranslationBlock TranslationBlock
    # ctypedef VirtIODevice VirtIODevice
    # ctypedef Visitor Visitor
    # ctypedef VMChangeStateEntry VMChangeStateEntry
    # ctypedef VMStateDescription VMStateDescription
    ctypedef IRQState* qemu_irq
    ctypedef void (*qemu_irq_handler)(void*, int, int)
    ctypedef bint (*MigrationLoadThread)(void*, bint*, Error**)
    ctypedef bint (*SaveCompletePrecopyThreadHandler)(SaveCompletePrecopyThreadData*, Error**)


