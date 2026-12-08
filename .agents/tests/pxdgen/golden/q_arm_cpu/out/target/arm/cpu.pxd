from libc.stdint cimport uint32_t as uint32_t
from libc.stdint cimport uint64_t as uint64_t
from libc.stdint cimport uint8_t as uint8_t
from libc.stdint cimport int32_t as int32_t
from libc.stddef cimport size_t as size_t

cdef extern from "target/arm/cpu.h":
    cdef enum pxdgen_anon_toplevel_0:
        R_SVCR_SM_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_1:
        R_SVCR_SM_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_2:
        R_SVCR_SM_MASK = 1
    cdef enum pxdgen_anon_toplevel_3:
        R_SVCR_ZA_SHIFT = 1
    cdef enum pxdgen_anon_toplevel_4:
        R_SVCR_ZA_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_5:
        R_SVCR_ZA_MASK = 2
    cdef enum pxdgen_anon_toplevel_6:
        R_SMCR_LEN_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_7:
        R_SMCR_LEN_LENGTH = 4
    cdef enum pxdgen_anon_toplevel_8:
        R_SMCR_LEN_MASK = 15
    cdef enum pxdgen_anon_toplevel_9:
        R_SMCR_EZT0_SHIFT = 30
    cdef enum pxdgen_anon_toplevel_10:
        R_SMCR_EZT0_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_11:
        R_SMCR_EZT0_MASK = 1073741824
    cdef enum pxdgen_anon_toplevel_12:
        R_SMCR_FA64_SHIFT = 31
    cdef enum pxdgen_anon_toplevel_13:
        R_SMCR_FA64_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_14:
        R_SMCR_FA64_MASK = 2147483648
    cdef enum pxdgen_anon_toplevel_15:
        R_V7M_CCR_NONBASETHRDENA_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_16:
        R_V7M_CCR_NONBASETHRDENA_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_17:
        R_V7M_CCR_NONBASETHRDENA_MASK = 1
    cdef enum pxdgen_anon_toplevel_18:
        R_V7M_CCR_USERSETMPEND_SHIFT = 1
    cdef enum pxdgen_anon_toplevel_19:
        R_V7M_CCR_USERSETMPEND_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_20:
        R_V7M_CCR_USERSETMPEND_MASK = 2
    cdef enum pxdgen_anon_toplevel_21:
        R_V7M_CCR_UNALIGN_TRP_SHIFT = 3
    cdef enum pxdgen_anon_toplevel_22:
        R_V7M_CCR_UNALIGN_TRP_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_23:
        R_V7M_CCR_UNALIGN_TRP_MASK = 8
    cdef enum pxdgen_anon_toplevel_24:
        R_V7M_CCR_DIV_0_TRP_SHIFT = 4
    cdef enum pxdgen_anon_toplevel_25:
        R_V7M_CCR_DIV_0_TRP_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_26:
        R_V7M_CCR_DIV_0_TRP_MASK = 16
    cdef enum pxdgen_anon_toplevel_27:
        R_V7M_CCR_BFHFNMIGN_SHIFT = 8
    cdef enum pxdgen_anon_toplevel_28:
        R_V7M_CCR_BFHFNMIGN_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_29:
        R_V7M_CCR_BFHFNMIGN_MASK = 256
    cdef enum pxdgen_anon_toplevel_30:
        R_V7M_CCR_STKALIGN_SHIFT = 9
    cdef enum pxdgen_anon_toplevel_31:
        R_V7M_CCR_STKALIGN_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_32:
        R_V7M_CCR_STKALIGN_MASK = 512
    cdef enum pxdgen_anon_toplevel_33:
        R_V7M_CCR_STKOFHFNMIGN_SHIFT = 10
    cdef enum pxdgen_anon_toplevel_34:
        R_V7M_CCR_STKOFHFNMIGN_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_35:
        R_V7M_CCR_STKOFHFNMIGN_MASK = 1024
    cdef enum pxdgen_anon_toplevel_36:
        R_V7M_CCR_DC_SHIFT = 16
    cdef enum pxdgen_anon_toplevel_37:
        R_V7M_CCR_DC_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_38:
        R_V7M_CCR_DC_MASK = 65536
    cdef enum pxdgen_anon_toplevel_39:
        R_V7M_CCR_IC_SHIFT = 17
    cdef enum pxdgen_anon_toplevel_40:
        R_V7M_CCR_IC_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_41:
        R_V7M_CCR_IC_MASK = 131072
    cdef enum pxdgen_anon_toplevel_42:
        R_V7M_CCR_BP_SHIFT = 18
    cdef enum pxdgen_anon_toplevel_43:
        R_V7M_CCR_BP_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_44:
        R_V7M_CCR_BP_MASK = 262144
    cdef enum pxdgen_anon_toplevel_45:
        R_V7M_CCR_LOB_SHIFT = 19
    cdef enum pxdgen_anon_toplevel_46:
        R_V7M_CCR_LOB_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_47:
        R_V7M_CCR_LOB_MASK = 524288
    cdef enum pxdgen_anon_toplevel_48:
        R_V7M_CCR_TRD_SHIFT = 20
    cdef enum pxdgen_anon_toplevel_49:
        R_V7M_CCR_TRD_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_50:
        R_V7M_CCR_TRD_MASK = 1048576
    cdef enum pxdgen_anon_toplevel_51:
        R_V7M_SCR_SLEEPONEXIT_SHIFT = 1
    cdef enum pxdgen_anon_toplevel_52:
        R_V7M_SCR_SLEEPONEXIT_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_53:
        R_V7M_SCR_SLEEPONEXIT_MASK = 2
    cdef enum pxdgen_anon_toplevel_54:
        R_V7M_SCR_SLEEPDEEP_SHIFT = 2
    cdef enum pxdgen_anon_toplevel_55:
        R_V7M_SCR_SLEEPDEEP_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_56:
        R_V7M_SCR_SLEEPDEEP_MASK = 4
    cdef enum pxdgen_anon_toplevel_57:
        R_V7M_SCR_SLEEPDEEPS_SHIFT = 3
    cdef enum pxdgen_anon_toplevel_58:
        R_V7M_SCR_SLEEPDEEPS_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_59:
        R_V7M_SCR_SLEEPDEEPS_MASK = 8
    cdef enum pxdgen_anon_toplevel_60:
        R_V7M_SCR_SEVONPEND_SHIFT = 4
    cdef enum pxdgen_anon_toplevel_61:
        R_V7M_SCR_SEVONPEND_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_62:
        R_V7M_SCR_SEVONPEND_MASK = 16
    cdef enum pxdgen_anon_toplevel_63:
        R_V7M_AIRCR_VECTRESET_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_64:
        R_V7M_AIRCR_VECTRESET_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_65:
        R_V7M_AIRCR_VECTRESET_MASK = 1
    cdef enum pxdgen_anon_toplevel_66:
        R_V7M_AIRCR_VECTCLRACTIVE_SHIFT = 1
    cdef enum pxdgen_anon_toplevel_67:
        R_V7M_AIRCR_VECTCLRACTIVE_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_68:
        R_V7M_AIRCR_VECTCLRACTIVE_MASK = 2
    cdef enum pxdgen_anon_toplevel_69:
        R_V7M_AIRCR_SYSRESETREQ_SHIFT = 2
    cdef enum pxdgen_anon_toplevel_70:
        R_V7M_AIRCR_SYSRESETREQ_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_71:
        R_V7M_AIRCR_SYSRESETREQ_MASK = 4
    cdef enum pxdgen_anon_toplevel_72:
        R_V7M_AIRCR_SYSRESETREQS_SHIFT = 3
    cdef enum pxdgen_anon_toplevel_73:
        R_V7M_AIRCR_SYSRESETREQS_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_74:
        R_V7M_AIRCR_SYSRESETREQS_MASK = 8
    cdef enum pxdgen_anon_toplevel_75:
        R_V7M_AIRCR_PRIGROUP_SHIFT = 8
    cdef enum pxdgen_anon_toplevel_76:
        R_V7M_AIRCR_PRIGROUP_LENGTH = 3
    cdef enum pxdgen_anon_toplevel_77:
        R_V7M_AIRCR_PRIGROUP_MASK = 1792
    cdef enum pxdgen_anon_toplevel_78:
        R_V7M_AIRCR_BFHFNMINS_SHIFT = 13
    cdef enum pxdgen_anon_toplevel_79:
        R_V7M_AIRCR_BFHFNMINS_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_80:
        R_V7M_AIRCR_BFHFNMINS_MASK = 8192
    cdef enum pxdgen_anon_toplevel_81:
        R_V7M_AIRCR_PRIS_SHIFT = 14
    cdef enum pxdgen_anon_toplevel_82:
        R_V7M_AIRCR_PRIS_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_83:
        R_V7M_AIRCR_PRIS_MASK = 16384
    cdef enum pxdgen_anon_toplevel_84:
        R_V7M_AIRCR_ENDIANNESS_SHIFT = 15
    cdef enum pxdgen_anon_toplevel_85:
        R_V7M_AIRCR_ENDIANNESS_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_86:
        R_V7M_AIRCR_ENDIANNESS_MASK = 32768
    cdef enum pxdgen_anon_toplevel_87:
        R_V7M_AIRCR_VECTKEY_SHIFT = 16
    cdef enum pxdgen_anon_toplevel_88:
        R_V7M_AIRCR_VECTKEY_LENGTH = 16
    cdef enum pxdgen_anon_toplevel_89:
        R_V7M_AIRCR_VECTKEY_MASK = 4294901760
    cdef enum pxdgen_anon_toplevel_90:
        R_V7M_CFSR_IACCVIOL_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_91:
        R_V7M_CFSR_IACCVIOL_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_92:
        R_V7M_CFSR_IACCVIOL_MASK = 1
    cdef enum pxdgen_anon_toplevel_93:
        R_V7M_CFSR_DACCVIOL_SHIFT = 1
    cdef enum pxdgen_anon_toplevel_94:
        R_V7M_CFSR_DACCVIOL_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_95:
        R_V7M_CFSR_DACCVIOL_MASK = 2
    cdef enum pxdgen_anon_toplevel_96:
        R_V7M_CFSR_MUNSTKERR_SHIFT = 3
    cdef enum pxdgen_anon_toplevel_97:
        R_V7M_CFSR_MUNSTKERR_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_98:
        R_V7M_CFSR_MUNSTKERR_MASK = 8
    cdef enum pxdgen_anon_toplevel_99:
        R_V7M_CFSR_MSTKERR_SHIFT = 4
    cdef enum pxdgen_anon_toplevel_100:
        R_V7M_CFSR_MSTKERR_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_101:
        R_V7M_CFSR_MSTKERR_MASK = 16
    cdef enum pxdgen_anon_toplevel_102:
        R_V7M_CFSR_MLSPERR_SHIFT = 5
    cdef enum pxdgen_anon_toplevel_103:
        R_V7M_CFSR_MLSPERR_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_104:
        R_V7M_CFSR_MLSPERR_MASK = 32
    cdef enum pxdgen_anon_toplevel_105:
        R_V7M_CFSR_MMARVALID_SHIFT = 7
    cdef enum pxdgen_anon_toplevel_106:
        R_V7M_CFSR_MMARVALID_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_107:
        R_V7M_CFSR_MMARVALID_MASK = 128
    cdef enum pxdgen_anon_toplevel_108:
        R_V7M_CFSR_IBUSERR_SHIFT = 8
    cdef enum pxdgen_anon_toplevel_109:
        R_V7M_CFSR_IBUSERR_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_110:
        R_V7M_CFSR_IBUSERR_MASK = 256
    cdef enum pxdgen_anon_toplevel_111:
        R_V7M_CFSR_PRECISERR_SHIFT = 9
    cdef enum pxdgen_anon_toplevel_112:
        R_V7M_CFSR_PRECISERR_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_113:
        R_V7M_CFSR_PRECISERR_MASK = 512
    cdef enum pxdgen_anon_toplevel_114:
        R_V7M_CFSR_IMPRECISERR_SHIFT = 10
    cdef enum pxdgen_anon_toplevel_115:
        R_V7M_CFSR_IMPRECISERR_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_116:
        R_V7M_CFSR_IMPRECISERR_MASK = 1024
    cdef enum pxdgen_anon_toplevel_117:
        R_V7M_CFSR_UNSTKERR_SHIFT = 11
    cdef enum pxdgen_anon_toplevel_118:
        R_V7M_CFSR_UNSTKERR_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_119:
        R_V7M_CFSR_UNSTKERR_MASK = 2048
    cdef enum pxdgen_anon_toplevel_120:
        R_V7M_CFSR_STKERR_SHIFT = 12
    cdef enum pxdgen_anon_toplevel_121:
        R_V7M_CFSR_STKERR_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_122:
        R_V7M_CFSR_STKERR_MASK = 4096
    cdef enum pxdgen_anon_toplevel_123:
        R_V7M_CFSR_LSPERR_SHIFT = 13
    cdef enum pxdgen_anon_toplevel_124:
        R_V7M_CFSR_LSPERR_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_125:
        R_V7M_CFSR_LSPERR_MASK = 8192
    cdef enum pxdgen_anon_toplevel_126:
        R_V7M_CFSR_BFARVALID_SHIFT = 15
    cdef enum pxdgen_anon_toplevel_127:
        R_V7M_CFSR_BFARVALID_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_128:
        R_V7M_CFSR_BFARVALID_MASK = 32768
    cdef enum pxdgen_anon_toplevel_129:
        R_V7M_CFSR_UNDEFINSTR_SHIFT = 16
    cdef enum pxdgen_anon_toplevel_130:
        R_V7M_CFSR_UNDEFINSTR_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_131:
        R_V7M_CFSR_UNDEFINSTR_MASK = 65536
    cdef enum pxdgen_anon_toplevel_132:
        R_V7M_CFSR_INVSTATE_SHIFT = 17
    cdef enum pxdgen_anon_toplevel_133:
        R_V7M_CFSR_INVSTATE_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_134:
        R_V7M_CFSR_INVSTATE_MASK = 131072
    cdef enum pxdgen_anon_toplevel_135:
        R_V7M_CFSR_INVPC_SHIFT = 18
    cdef enum pxdgen_anon_toplevel_136:
        R_V7M_CFSR_INVPC_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_137:
        R_V7M_CFSR_INVPC_MASK = 262144
    cdef enum pxdgen_anon_toplevel_138:
        R_V7M_CFSR_NOCP_SHIFT = 19
    cdef enum pxdgen_anon_toplevel_139:
        R_V7M_CFSR_NOCP_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_140:
        R_V7M_CFSR_NOCP_MASK = 524288
    cdef enum pxdgen_anon_toplevel_141:
        R_V7M_CFSR_STKOF_SHIFT = 20
    cdef enum pxdgen_anon_toplevel_142:
        R_V7M_CFSR_STKOF_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_143:
        R_V7M_CFSR_STKOF_MASK = 1048576
    cdef enum pxdgen_anon_toplevel_144:
        R_V7M_CFSR_UNALIGNED_SHIFT = 24
    cdef enum pxdgen_anon_toplevel_145:
        R_V7M_CFSR_UNALIGNED_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_146:
        R_V7M_CFSR_UNALIGNED_MASK = 16777216
    cdef enum pxdgen_anon_toplevel_147:
        R_V7M_CFSR_DIVBYZERO_SHIFT = 25
    cdef enum pxdgen_anon_toplevel_148:
        R_V7M_CFSR_DIVBYZERO_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_149:
        R_V7M_CFSR_DIVBYZERO_MASK = 33554432
    cdef enum pxdgen_anon_toplevel_150:
        R_V7M_CFSR_MMFSR_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_151:
        R_V7M_CFSR_MMFSR_LENGTH = 8
    cdef enum pxdgen_anon_toplevel_152:
        R_V7M_CFSR_MMFSR_MASK = 255
    cdef enum pxdgen_anon_toplevel_153:
        R_V7M_CFSR_BFSR_SHIFT = 8
    cdef enum pxdgen_anon_toplevel_154:
        R_V7M_CFSR_BFSR_LENGTH = 8
    cdef enum pxdgen_anon_toplevel_155:
        R_V7M_CFSR_BFSR_MASK = 65280
    cdef enum pxdgen_anon_toplevel_156:
        R_V7M_CFSR_UFSR_SHIFT = 16
    cdef enum pxdgen_anon_toplevel_157:
        R_V7M_CFSR_UFSR_LENGTH = 16
    cdef enum pxdgen_anon_toplevel_158:
        R_V7M_CFSR_UFSR_MASK = 4294901760
    cdef enum pxdgen_anon_toplevel_159:
        R_V7M_HFSR_VECTTBL_SHIFT = 1
    cdef enum pxdgen_anon_toplevel_160:
        R_V7M_HFSR_VECTTBL_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_161:
        R_V7M_HFSR_VECTTBL_MASK = 2
    cdef enum pxdgen_anon_toplevel_162:
        R_V7M_HFSR_FORCED_SHIFT = 30
    cdef enum pxdgen_anon_toplevel_163:
        R_V7M_HFSR_FORCED_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_164:
        R_V7M_HFSR_FORCED_MASK = 1073741824
    cdef enum pxdgen_anon_toplevel_165:
        R_V7M_HFSR_DEBUGEVT_SHIFT = 31
    cdef enum pxdgen_anon_toplevel_166:
        R_V7M_HFSR_DEBUGEVT_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_167:
        R_V7M_HFSR_DEBUGEVT_MASK = 2147483648
    cdef enum pxdgen_anon_toplevel_168:
        R_V7M_DFSR_HALTED_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_169:
        R_V7M_DFSR_HALTED_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_170:
        R_V7M_DFSR_HALTED_MASK = 1
    cdef enum pxdgen_anon_toplevel_171:
        R_V7M_DFSR_BKPT_SHIFT = 1
    cdef enum pxdgen_anon_toplevel_172:
        R_V7M_DFSR_BKPT_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_173:
        R_V7M_DFSR_BKPT_MASK = 2
    cdef enum pxdgen_anon_toplevel_174:
        R_V7M_DFSR_DWTTRAP_SHIFT = 2
    cdef enum pxdgen_anon_toplevel_175:
        R_V7M_DFSR_DWTTRAP_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_176:
        R_V7M_DFSR_DWTTRAP_MASK = 4
    cdef enum pxdgen_anon_toplevel_177:
        R_V7M_DFSR_VCATCH_SHIFT = 3
    cdef enum pxdgen_anon_toplevel_178:
        R_V7M_DFSR_VCATCH_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_179:
        R_V7M_DFSR_VCATCH_MASK = 8
    cdef enum pxdgen_anon_toplevel_180:
        R_V7M_DFSR_EXTERNAL_SHIFT = 4
    cdef enum pxdgen_anon_toplevel_181:
        R_V7M_DFSR_EXTERNAL_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_182:
        R_V7M_DFSR_EXTERNAL_MASK = 16
    cdef enum pxdgen_anon_toplevel_183:
        R_V7M_SFSR_INVEP_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_184:
        R_V7M_SFSR_INVEP_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_185:
        R_V7M_SFSR_INVEP_MASK = 1
    cdef enum pxdgen_anon_toplevel_186:
        R_V7M_SFSR_INVIS_SHIFT = 1
    cdef enum pxdgen_anon_toplevel_187:
        R_V7M_SFSR_INVIS_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_188:
        R_V7M_SFSR_INVIS_MASK = 2
    cdef enum pxdgen_anon_toplevel_189:
        R_V7M_SFSR_INVER_SHIFT = 2
    cdef enum pxdgen_anon_toplevel_190:
        R_V7M_SFSR_INVER_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_191:
        R_V7M_SFSR_INVER_MASK = 4
    cdef enum pxdgen_anon_toplevel_192:
        R_V7M_SFSR_AUVIOL_SHIFT = 3
    cdef enum pxdgen_anon_toplevel_193:
        R_V7M_SFSR_AUVIOL_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_194:
        R_V7M_SFSR_AUVIOL_MASK = 8
    cdef enum pxdgen_anon_toplevel_195:
        R_V7M_SFSR_INVTRAN_SHIFT = 4
    cdef enum pxdgen_anon_toplevel_196:
        R_V7M_SFSR_INVTRAN_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_197:
        R_V7M_SFSR_INVTRAN_MASK = 16
    cdef enum pxdgen_anon_toplevel_198:
        R_V7M_SFSR_LSPERR_SHIFT = 5
    cdef enum pxdgen_anon_toplevel_199:
        R_V7M_SFSR_LSPERR_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_200:
        R_V7M_SFSR_LSPERR_MASK = 32
    cdef enum pxdgen_anon_toplevel_201:
        R_V7M_SFSR_SFARVALID_SHIFT = 6
    cdef enum pxdgen_anon_toplevel_202:
        R_V7M_SFSR_SFARVALID_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_203:
        R_V7M_SFSR_SFARVALID_MASK = 64
    cdef enum pxdgen_anon_toplevel_204:
        R_V7M_SFSR_LSERR_SHIFT = 7
    cdef enum pxdgen_anon_toplevel_205:
        R_V7M_SFSR_LSERR_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_206:
        R_V7M_SFSR_LSERR_MASK = 128
    cdef enum pxdgen_anon_toplevel_207:
        R_V7M_MPU_CTRL_ENABLE_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_208:
        R_V7M_MPU_CTRL_ENABLE_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_209:
        R_V7M_MPU_CTRL_ENABLE_MASK = 1
    cdef enum pxdgen_anon_toplevel_210:
        R_V7M_MPU_CTRL_HFNMIENA_SHIFT = 1
    cdef enum pxdgen_anon_toplevel_211:
        R_V7M_MPU_CTRL_HFNMIENA_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_212:
        R_V7M_MPU_CTRL_HFNMIENA_MASK = 2
    cdef enum pxdgen_anon_toplevel_213:
        R_V7M_MPU_CTRL_PRIVDEFENA_SHIFT = 2
    cdef enum pxdgen_anon_toplevel_214:
        R_V7M_MPU_CTRL_PRIVDEFENA_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_215:
        R_V7M_MPU_CTRL_PRIVDEFENA_MASK = 4
    cdef enum pxdgen_anon_toplevel_216:
        R_V7M_CLIDR_CTYPE_ALL_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_217:
        R_V7M_CLIDR_CTYPE_ALL_LENGTH = 21
    cdef enum pxdgen_anon_toplevel_218:
        R_V7M_CLIDR_CTYPE_ALL_MASK = 2097151
    cdef enum pxdgen_anon_toplevel_219:
        R_V7M_CLIDR_LOUIS_SHIFT = 21
    cdef enum pxdgen_anon_toplevel_220:
        R_V7M_CLIDR_LOUIS_LENGTH = 3
    cdef enum pxdgen_anon_toplevel_221:
        R_V7M_CLIDR_LOUIS_MASK = 14680064
    cdef enum pxdgen_anon_toplevel_222:
        R_V7M_CLIDR_LOC_SHIFT = 24
    cdef enum pxdgen_anon_toplevel_223:
        R_V7M_CLIDR_LOC_LENGTH = 3
    cdef enum pxdgen_anon_toplevel_224:
        R_V7M_CLIDR_LOC_MASK = 117440512
    cdef enum pxdgen_anon_toplevel_225:
        R_V7M_CLIDR_LOUU_SHIFT = 27
    cdef enum pxdgen_anon_toplevel_226:
        R_V7M_CLIDR_LOUU_LENGTH = 3
    cdef enum pxdgen_anon_toplevel_227:
        R_V7M_CLIDR_LOUU_MASK = 939524096
    cdef enum pxdgen_anon_toplevel_228:
        R_V7M_CLIDR_ICB_SHIFT = 30
    cdef enum pxdgen_anon_toplevel_229:
        R_V7M_CLIDR_ICB_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_230:
        R_V7M_CLIDR_ICB_MASK = 3221225472
    cdef enum pxdgen_anon_toplevel_231:
        R_V7M_CSSELR_IND_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_232:
        R_V7M_CSSELR_IND_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_233:
        R_V7M_CSSELR_IND_MASK = 1
    cdef enum pxdgen_anon_toplevel_234:
        R_V7M_CSSELR_LEVEL_SHIFT = 1
    cdef enum pxdgen_anon_toplevel_235:
        R_V7M_CSSELR_LEVEL_LENGTH = 3
    cdef enum pxdgen_anon_toplevel_236:
        R_V7M_CSSELR_LEVEL_MASK = 14
    cdef enum pxdgen_anon_toplevel_237:
        R_V7M_CSSELR_INDEX_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_238:
        R_V7M_CSSELR_INDEX_LENGTH = 4
    cdef enum pxdgen_anon_toplevel_239:
        R_V7M_CSSELR_INDEX_MASK = 15
    cdef enum pxdgen_anon_toplevel_240:
        R_V7M_FPCCR_LSPACT_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_241:
        R_V7M_FPCCR_LSPACT_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_242:
        R_V7M_FPCCR_LSPACT_MASK = 1
    cdef enum pxdgen_anon_toplevel_243:
        R_V7M_FPCCR_USER_SHIFT = 1
    cdef enum pxdgen_anon_toplevel_244:
        R_V7M_FPCCR_USER_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_245:
        R_V7M_FPCCR_USER_MASK = 2
    cdef enum pxdgen_anon_toplevel_246:
        R_V7M_FPCCR_S_SHIFT = 2
    cdef enum pxdgen_anon_toplevel_247:
        R_V7M_FPCCR_S_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_248:
        R_V7M_FPCCR_S_MASK = 4
    cdef enum pxdgen_anon_toplevel_249:
        R_V7M_FPCCR_THREAD_SHIFT = 3
    cdef enum pxdgen_anon_toplevel_250:
        R_V7M_FPCCR_THREAD_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_251:
        R_V7M_FPCCR_THREAD_MASK = 8
    cdef enum pxdgen_anon_toplevel_252:
        R_V7M_FPCCR_HFRDY_SHIFT = 4
    cdef enum pxdgen_anon_toplevel_253:
        R_V7M_FPCCR_HFRDY_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_254:
        R_V7M_FPCCR_HFRDY_MASK = 16
    cdef enum pxdgen_anon_toplevel_255:
        R_V7M_FPCCR_MMRDY_SHIFT = 5
    cdef enum pxdgen_anon_toplevel_256:
        R_V7M_FPCCR_MMRDY_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_257:
        R_V7M_FPCCR_MMRDY_MASK = 32
    cdef enum pxdgen_anon_toplevel_258:
        R_V7M_FPCCR_BFRDY_SHIFT = 6
    cdef enum pxdgen_anon_toplevel_259:
        R_V7M_FPCCR_BFRDY_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_260:
        R_V7M_FPCCR_BFRDY_MASK = 64
    cdef enum pxdgen_anon_toplevel_261:
        R_V7M_FPCCR_SFRDY_SHIFT = 7
    cdef enum pxdgen_anon_toplevel_262:
        R_V7M_FPCCR_SFRDY_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_263:
        R_V7M_FPCCR_SFRDY_MASK = 128
    cdef enum pxdgen_anon_toplevel_264:
        R_V7M_FPCCR_MONRDY_SHIFT = 8
    cdef enum pxdgen_anon_toplevel_265:
        R_V7M_FPCCR_MONRDY_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_266:
        R_V7M_FPCCR_MONRDY_MASK = 256
    cdef enum pxdgen_anon_toplevel_267:
        R_V7M_FPCCR_SPLIMVIOL_SHIFT = 9
    cdef enum pxdgen_anon_toplevel_268:
        R_V7M_FPCCR_SPLIMVIOL_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_269:
        R_V7M_FPCCR_SPLIMVIOL_MASK = 512
    cdef enum pxdgen_anon_toplevel_270:
        R_V7M_FPCCR_UFRDY_SHIFT = 10
    cdef enum pxdgen_anon_toplevel_271:
        R_V7M_FPCCR_UFRDY_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_272:
        R_V7M_FPCCR_UFRDY_MASK = 1024
    cdef enum pxdgen_anon_toplevel_273:
        R_V7M_FPCCR_RES0_SHIFT = 11
    cdef enum pxdgen_anon_toplevel_274:
        R_V7M_FPCCR_RES0_LENGTH = 15
    cdef enum pxdgen_anon_toplevel_275:
        R_V7M_FPCCR_RES0_MASK = 67106816
    cdef enum pxdgen_anon_toplevel_276:
        R_V7M_FPCCR_TS_SHIFT = 26
    cdef enum pxdgen_anon_toplevel_277:
        R_V7M_FPCCR_TS_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_278:
        R_V7M_FPCCR_TS_MASK = 67108864
    cdef enum pxdgen_anon_toplevel_279:
        R_V7M_FPCCR_CLRONRETS_SHIFT = 27
    cdef enum pxdgen_anon_toplevel_280:
        R_V7M_FPCCR_CLRONRETS_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_281:
        R_V7M_FPCCR_CLRONRETS_MASK = 134217728
    cdef enum pxdgen_anon_toplevel_282:
        R_V7M_FPCCR_CLRONRET_SHIFT = 28
    cdef enum pxdgen_anon_toplevel_283:
        R_V7M_FPCCR_CLRONRET_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_284:
        R_V7M_FPCCR_CLRONRET_MASK = 268435456
    cdef enum pxdgen_anon_toplevel_285:
        R_V7M_FPCCR_LSPENS_SHIFT = 29
    cdef enum pxdgen_anon_toplevel_286:
        R_V7M_FPCCR_LSPENS_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_287:
        R_V7M_FPCCR_LSPENS_MASK = 536870912
    cdef enum pxdgen_anon_toplevel_288:
        R_V7M_FPCCR_LSPEN_SHIFT = 30
    cdef enum pxdgen_anon_toplevel_289:
        R_V7M_FPCCR_LSPEN_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_290:
        R_V7M_FPCCR_LSPEN_MASK = 1073741824
    cdef enum pxdgen_anon_toplevel_291:
        R_V7M_FPCCR_ASPEN_SHIFT = 31
    cdef enum pxdgen_anon_toplevel_292:
        R_V7M_FPCCR_ASPEN_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_293:
        R_V7M_FPCCR_ASPEN_MASK = 2147483648
    cdef enum pxdgen_anon_toplevel_294:
        R_V7M_VPR_P0_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_295:
        R_V7M_VPR_P0_LENGTH = 16
    cdef enum pxdgen_anon_toplevel_296:
        R_V7M_VPR_P0_MASK = 65535
    cdef enum pxdgen_anon_toplevel_297:
        R_V7M_VPR_MASK01_SHIFT = 16
    cdef enum pxdgen_anon_toplevel_298:
        R_V7M_VPR_MASK01_LENGTH = 4
    cdef enum pxdgen_anon_toplevel_299:
        R_V7M_VPR_MASK01_MASK = 983040
    cdef enum pxdgen_anon_toplevel_300:
        R_V7M_VPR_MASK23_SHIFT = 20
    cdef enum pxdgen_anon_toplevel_301:
        R_V7M_VPR_MASK23_LENGTH = 4
    cdef enum pxdgen_anon_toplevel_302:
        R_V7M_VPR_MASK23_MASK = 15728640
    cdef enum pxdgen_anon_toplevel_303:
        R_GPCCR_PPS_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_304:
        R_GPCCR_PPS_LENGTH = 3
    cdef enum pxdgen_anon_toplevel_305:
        R_GPCCR_PPS_MASK = 7
    cdef enum pxdgen_anon_toplevel_306:
        R_GPCCR_RLPAD_SHIFT = 5
    cdef enum pxdgen_anon_toplevel_307:
        R_GPCCR_RLPAD_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_308:
        R_GPCCR_RLPAD_MASK = 32
    cdef enum pxdgen_anon_toplevel_309:
        R_GPCCR_NSPAD_SHIFT = 6
    cdef enum pxdgen_anon_toplevel_310:
        R_GPCCR_NSPAD_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_311:
        R_GPCCR_NSPAD_MASK = 64
    cdef enum pxdgen_anon_toplevel_312:
        R_GPCCR_SPAD_SHIFT = 7
    cdef enum pxdgen_anon_toplevel_313:
        R_GPCCR_SPAD_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_314:
        R_GPCCR_SPAD_MASK = 128
    cdef enum pxdgen_anon_toplevel_315:
        R_GPCCR_IRGN_SHIFT = 8
    cdef enum pxdgen_anon_toplevel_316:
        R_GPCCR_IRGN_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_317:
        R_GPCCR_IRGN_MASK = 768
    cdef enum pxdgen_anon_toplevel_318:
        R_GPCCR_ORGN_SHIFT = 10
    cdef enum pxdgen_anon_toplevel_319:
        R_GPCCR_ORGN_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_320:
        R_GPCCR_ORGN_MASK = 3072
    cdef enum pxdgen_anon_toplevel_321:
        R_GPCCR_SH_SHIFT = 12
    cdef enum pxdgen_anon_toplevel_322:
        R_GPCCR_SH_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_323:
        R_GPCCR_SH_MASK = 12288
    cdef enum pxdgen_anon_toplevel_324:
        R_GPCCR_PGS_SHIFT = 14
    cdef enum pxdgen_anon_toplevel_325:
        R_GPCCR_PGS_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_326:
        R_GPCCR_PGS_MASK = 49152
    cdef enum pxdgen_anon_toplevel_327:
        R_GPCCR_GPC_SHIFT = 16
    cdef enum pxdgen_anon_toplevel_328:
        R_GPCCR_GPC_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_329:
        R_GPCCR_GPC_MASK = 65536
    cdef enum pxdgen_anon_toplevel_330:
        R_GPCCR_GPCP_SHIFT = 17
    cdef enum pxdgen_anon_toplevel_331:
        R_GPCCR_GPCP_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_332:
        R_GPCCR_GPCP_MASK = 131072
    cdef enum pxdgen_anon_toplevel_333:
        R_GPCCR_TBGPCD_SHIFT = 18
    cdef enum pxdgen_anon_toplevel_334:
        R_GPCCR_TBGPCD_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_335:
        R_GPCCR_TBGPCD_MASK = 262144
    cdef enum pxdgen_anon_toplevel_336:
        R_GPCCR_NSO_SHIFT = 19
    cdef enum pxdgen_anon_toplevel_337:
        R_GPCCR_NSO_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_338:
        R_GPCCR_NSO_MASK = 524288
    cdef enum pxdgen_anon_toplevel_339:
        R_GPCCR_L0GPTSZ_SHIFT = 20
    cdef enum pxdgen_anon_toplevel_340:
        R_GPCCR_L0GPTSZ_LENGTH = 4
    cdef enum pxdgen_anon_toplevel_341:
        R_GPCCR_L0GPTSZ_MASK = 15728640
    cdef enum pxdgen_anon_toplevel_342:
        R_GPCCR_APPSAA_SHIFT = 24
    cdef enum pxdgen_anon_toplevel_343:
        R_GPCCR_APPSAA_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_344:
        R_GPCCR_APPSAA_MASK = 16777216
    cdef enum pxdgen_anon_toplevel_345:
        R_GPCCR_SA_SHIFT = 25
    cdef enum pxdgen_anon_toplevel_346:
        R_GPCCR_SA_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_347:
        R_GPCCR_SA_MASK = 33554432
    cdef enum pxdgen_anon_toplevel_348:
        R_GPCCR_NSP_SHIFT = 26
    cdef enum pxdgen_anon_toplevel_349:
        R_GPCCR_NSP_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_350:
        R_GPCCR_NSP_MASK = 67108864
    cdef enum pxdgen_anon_toplevel_351:
        R_GPCCR_NA6_SHIFT = 27
    cdef enum pxdgen_anon_toplevel_352:
        R_GPCCR_NA6_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_353:
        R_GPCCR_NA6_MASK = 134217728
    cdef enum pxdgen_anon_toplevel_354:
        R_GPCCR_NA7_SHIFT = 28
    cdef enum pxdgen_anon_toplevel_355:
        R_GPCCR_NA7_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_356:
        R_GPCCR_NA7_MASK = 268435456
    cdef enum pxdgen_anon_toplevel_357:
        R_GPCCR_GPCBW_SHIFT = 29
    cdef enum pxdgen_anon_toplevel_358:
        R_GPCCR_GPCBW_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_359:
        R_GPCCR_GPCBW_MASK = 536870912
    cdef enum pxdgen_anon_toplevel_360:
        R_GPCBW_BWSIZE_SHIFT = 37
    cdef enum pxdgen_anon_toplevel_361:
        R_GPCBW_BWSIZE_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_362:
        R_GPCBW_BWSIZE_MASK = 412316860416
    cdef enum pxdgen_anon_toplevel_363:
        R_GPCBW_BWSTRIDE_SHIFT = 32
    cdef enum pxdgen_anon_toplevel_364:
        R_GPCBW_BWSTRIDE_LENGTH = 5
    cdef enum pxdgen_anon_toplevel_365:
        R_GPCBW_BWSTRIDE_MASK = 133143986176
    cdef enum pxdgen_anon_toplevel_366:
        R_GPCBW_BWADDR_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_367:
        R_GPCBW_BWADDR_LENGTH = 25
    cdef enum pxdgen_anon_toplevel_368:
        R_GPCBW_BWADDR_MASK = 33554431
    cdef enum pxdgen_anon_toplevel_369:
        R_MFAR_FPA_SHIFT = 12
    cdef enum pxdgen_anon_toplevel_370:
        R_MFAR_FPA_LENGTH = 40
    cdef enum pxdgen_anon_toplevel_371:
        R_MFAR_FPA_MASK = 4503599627366400
    cdef enum pxdgen_anon_toplevel_372:
        R_MFAR_NSE_SHIFT = 62
    cdef enum pxdgen_anon_toplevel_373:
        R_MFAR_NSE_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_374:
        R_MFAR_NSE_MASK = 4611686018427387904
    cdef enum pxdgen_anon_toplevel_375:
        R_MFAR_NS_SHIFT = 63
    cdef enum pxdgen_anon_toplevel_376:
        R_MFAR_NS_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_377:
        R_MFAR_NS_MASK = 9223372036854775808
    cdef enum pxdgen_anon_toplevel_378:
        R_TBFLAG_ANY_AARCH64_STATE_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_379:
        R_TBFLAG_ANY_AARCH64_STATE_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_380:
        R_TBFLAG_ANY_AARCH64_STATE_MASK = 1
    cdef enum pxdgen_anon_toplevel_381:
        R_TBFLAG_ANY_SS_ACTIVE_SHIFT = 1
    cdef enum pxdgen_anon_toplevel_382:
        R_TBFLAG_ANY_SS_ACTIVE_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_383:
        R_TBFLAG_ANY_SS_ACTIVE_MASK = 2
    cdef enum pxdgen_anon_toplevel_384:
        R_TBFLAG_ANY_PSTATE__SS_SHIFT = 2
    cdef enum pxdgen_anon_toplevel_385:
        R_TBFLAG_ANY_PSTATE__SS_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_386:
        R_TBFLAG_ANY_PSTATE__SS_MASK = 4
    cdef enum pxdgen_anon_toplevel_387:
        R_TBFLAG_ANY_BE_DATA_SHIFT = 3
    cdef enum pxdgen_anon_toplevel_388:
        R_TBFLAG_ANY_BE_DATA_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_389:
        R_TBFLAG_ANY_BE_DATA_MASK = 8
    cdef enum pxdgen_anon_toplevel_390:
        R_TBFLAG_ANY_MMUIDX_SHIFT = 4
    cdef enum pxdgen_anon_toplevel_391:
        R_TBFLAG_ANY_MMUIDX_LENGTH = 4
    cdef enum pxdgen_anon_toplevel_392:
        R_TBFLAG_ANY_MMUIDX_MASK = 240
    cdef enum pxdgen_anon_toplevel_393:
        R_TBFLAG_ANY_FPEXC_EL_SHIFT = 8
    cdef enum pxdgen_anon_toplevel_394:
        R_TBFLAG_ANY_FPEXC_EL_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_395:
        R_TBFLAG_ANY_FPEXC_EL_MASK = 768
    cdef enum pxdgen_anon_toplevel_396:
        R_TBFLAG_ANY_ALIGN_MEM_SHIFT = 10
    cdef enum pxdgen_anon_toplevel_397:
        R_TBFLAG_ANY_ALIGN_MEM_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_398:
        R_TBFLAG_ANY_ALIGN_MEM_MASK = 1024
    cdef enum pxdgen_anon_toplevel_399:
        R_TBFLAG_ANY_PSTATE__IL_SHIFT = 11
    cdef enum pxdgen_anon_toplevel_400:
        R_TBFLAG_ANY_PSTATE__IL_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_401:
        R_TBFLAG_ANY_PSTATE__IL_MASK = 2048
    cdef enum pxdgen_anon_toplevel_402:
        R_TBFLAG_ANY_FGT_ACTIVE_SHIFT = 12
    cdef enum pxdgen_anon_toplevel_403:
        R_TBFLAG_ANY_FGT_ACTIVE_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_404:
        R_TBFLAG_ANY_FGT_ACTIVE_MASK = 4096
    cdef enum pxdgen_anon_toplevel_405:
        R_TBFLAG_ANY_FGT_SVC_SHIFT = 13
    cdef enum pxdgen_anon_toplevel_406:
        R_TBFLAG_ANY_FGT_SVC_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_407:
        R_TBFLAG_ANY_FGT_SVC_MASK = 8192
    cdef enum pxdgen_anon_toplevel_408:
        R_TBFLAG_ANY_PSTATE__UINJ_SHIFT = 14
    cdef enum pxdgen_anon_toplevel_409:
        R_TBFLAG_ANY_PSTATE__UINJ_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_410:
        R_TBFLAG_ANY_PSTATE__UINJ_MASK = 16384
    cdef enum pxdgen_anon_toplevel_411:
        R_TBFLAG_AM32_CONDEXEC_SHIFT = 24
    cdef enum pxdgen_anon_toplevel_412:
        R_TBFLAG_AM32_CONDEXEC_LENGTH = 8
    cdef enum pxdgen_anon_toplevel_413:
        R_TBFLAG_AM32_CONDEXEC_MASK = 4278190080
    cdef enum pxdgen_anon_toplevel_414:
        R_TBFLAG_AM32_THUMB_SHIFT = 23
    cdef enum pxdgen_anon_toplevel_415:
        R_TBFLAG_AM32_THUMB_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_416:
        R_TBFLAG_AM32_THUMB_MASK = 8388608
    cdef enum pxdgen_anon_toplevel_417:
        R_TBFLAG_A32_VECLEN_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_418:
        R_TBFLAG_A32_VECLEN_LENGTH = 3
    cdef enum pxdgen_anon_toplevel_419:
        R_TBFLAG_A32_VECLEN_MASK = 7
    cdef enum pxdgen_anon_toplevel_420:
        R_TBFLAG_A32_VECSTRIDE_SHIFT = 3
    cdef enum pxdgen_anon_toplevel_421:
        R_TBFLAG_A32_VECSTRIDE_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_422:
        R_TBFLAG_A32_VECSTRIDE_MASK = 24
    cdef enum pxdgen_anon_toplevel_423:
        R_TBFLAG_A32_VFPEN_SHIFT = 7
    cdef enum pxdgen_anon_toplevel_424:
        R_TBFLAG_A32_VFPEN_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_425:
        R_TBFLAG_A32_VFPEN_MASK = 128
    cdef enum pxdgen_anon_toplevel_426:
        R_TBFLAG_A32_SCTLR__B_SHIFT = 8
    cdef enum pxdgen_anon_toplevel_427:
        R_TBFLAG_A32_SCTLR__B_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_428:
        R_TBFLAG_A32_SCTLR__B_MASK = 256
    cdef enum pxdgen_anon_toplevel_429:
        R_TBFLAG_A32_HSTR_ACTIVE_SHIFT = 9
    cdef enum pxdgen_anon_toplevel_430:
        R_TBFLAG_A32_HSTR_ACTIVE_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_431:
        R_TBFLAG_A32_HSTR_ACTIVE_MASK = 512
    cdef enum pxdgen_anon_toplevel_432:
        R_TBFLAG_A32_NS_SHIFT = 10
    cdef enum pxdgen_anon_toplevel_433:
        R_TBFLAG_A32_NS_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_434:
        R_TBFLAG_A32_NS_MASK = 1024
    cdef enum pxdgen_anon_toplevel_435:
        R_TBFLAG_A32_SME_TRAP_NONSTREAMING_SHIFT = 11
    cdef enum pxdgen_anon_toplevel_436:
        R_TBFLAG_A32_SME_TRAP_NONSTREAMING_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_437:
        R_TBFLAG_A32_SME_TRAP_NONSTREAMING_MASK = 2048
    cdef enum pxdgen_anon_toplevel_438:
        R_TBFLAG_A32_NEONEXC_EL_SHIFT = 12
    cdef enum pxdgen_anon_toplevel_439:
        R_TBFLAG_A32_NEONEXC_EL_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_440:
        R_TBFLAG_A32_NEONEXC_EL_MASK = 12288
    cdef enum pxdgen_anon_toplevel_441:
        R_TBFLAG_A32_D32DIS_SHIFT = 14
    cdef enum pxdgen_anon_toplevel_442:
        R_TBFLAG_A32_D32DIS_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_443:
        R_TBFLAG_A32_D32DIS_MASK = 16384
    cdef enum pxdgen_anon_toplevel_444:
        R_TBFLAG_M32_HANDLER_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_445:
        R_TBFLAG_M32_HANDLER_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_446:
        R_TBFLAG_M32_HANDLER_MASK = 1
    cdef enum pxdgen_anon_toplevel_447:
        R_TBFLAG_M32_STACKCHECK_SHIFT = 1
    cdef enum pxdgen_anon_toplevel_448:
        R_TBFLAG_M32_STACKCHECK_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_449:
        R_TBFLAG_M32_STACKCHECK_MASK = 2
    cdef enum pxdgen_anon_toplevel_450:
        R_TBFLAG_M32_LSPACT_SHIFT = 2
    cdef enum pxdgen_anon_toplevel_451:
        R_TBFLAG_M32_LSPACT_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_452:
        R_TBFLAG_M32_LSPACT_MASK = 4
    cdef enum pxdgen_anon_toplevel_453:
        R_TBFLAG_M32_NEW_FP_CTXT_NEEDED_SHIFT = 3
    cdef enum pxdgen_anon_toplevel_454:
        R_TBFLAG_M32_NEW_FP_CTXT_NEEDED_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_455:
        R_TBFLAG_M32_NEW_FP_CTXT_NEEDED_MASK = 8
    cdef enum pxdgen_anon_toplevel_456:
        R_TBFLAG_M32_FPCCR_S_WRONG_SHIFT = 4
    cdef enum pxdgen_anon_toplevel_457:
        R_TBFLAG_M32_FPCCR_S_WRONG_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_458:
        R_TBFLAG_M32_FPCCR_S_WRONG_MASK = 16
    cdef enum pxdgen_anon_toplevel_459:
        R_TBFLAG_M32_MVE_NO_PRED_SHIFT = 5
    cdef enum pxdgen_anon_toplevel_460:
        R_TBFLAG_M32_MVE_NO_PRED_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_461:
        R_TBFLAG_M32_MVE_NO_PRED_MASK = 32
    cdef enum pxdgen_anon_toplevel_462:
        R_TBFLAG_M32_SECURE_SHIFT = 6
    cdef enum pxdgen_anon_toplevel_463:
        R_TBFLAG_M32_SECURE_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_464:
        R_TBFLAG_M32_SECURE_MASK = 64
    cdef enum pxdgen_anon_toplevel_465:
        R_TBFLAG_A64_TBII_SHIFT = 0
    cdef enum pxdgen_anon_toplevel_466:
        R_TBFLAG_A64_TBII_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_467:
        R_TBFLAG_A64_TBII_MASK = 3
    cdef enum pxdgen_anon_toplevel_468:
        R_TBFLAG_A64_SVEEXC_EL_SHIFT = 2
    cdef enum pxdgen_anon_toplevel_469:
        R_TBFLAG_A64_SVEEXC_EL_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_470:
        R_TBFLAG_A64_SVEEXC_EL_MASK = 12
    cdef enum pxdgen_anon_toplevel_471:
        R_TBFLAG_A64_VL_SHIFT = 4
    cdef enum pxdgen_anon_toplevel_472:
        R_TBFLAG_A64_VL_LENGTH = 4
    cdef enum pxdgen_anon_toplevel_473:
        R_TBFLAG_A64_VL_MASK = 240
    cdef enum pxdgen_anon_toplevel_474:
        R_TBFLAG_A64_PAUTH_ACTIVE_SHIFT = 8
    cdef enum pxdgen_anon_toplevel_475:
        R_TBFLAG_A64_PAUTH_ACTIVE_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_476:
        R_TBFLAG_A64_PAUTH_ACTIVE_MASK = 256
    cdef enum pxdgen_anon_toplevel_477:
        R_TBFLAG_A64_BT_SHIFT = 9
    cdef enum pxdgen_anon_toplevel_478:
        R_TBFLAG_A64_BT_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_479:
        R_TBFLAG_A64_BT_MASK = 512
    cdef enum pxdgen_anon_toplevel_480:
        R_TBFLAG_A64_BTYPE_SHIFT = 10
    cdef enum pxdgen_anon_toplevel_481:
        R_TBFLAG_A64_BTYPE_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_482:
        R_TBFLAG_A64_BTYPE_MASK = 3072
    cdef enum pxdgen_anon_toplevel_483:
        R_TBFLAG_A64_TBID_SHIFT = 12
    cdef enum pxdgen_anon_toplevel_484:
        R_TBFLAG_A64_TBID_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_485:
        R_TBFLAG_A64_TBID_MASK = 12288
    cdef enum pxdgen_anon_toplevel_486:
        R_TBFLAG_A64_UNPRIV_SHIFT = 14
    cdef enum pxdgen_anon_toplevel_487:
        R_TBFLAG_A64_UNPRIV_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_488:
        R_TBFLAG_A64_UNPRIV_MASK = 16384
    cdef enum pxdgen_anon_toplevel_489:
        R_TBFLAG_A64_ATA_SHIFT = 15
    cdef enum pxdgen_anon_toplevel_490:
        R_TBFLAG_A64_ATA_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_491:
        R_TBFLAG_A64_ATA_MASK = 32768
    cdef enum pxdgen_anon_toplevel_492:
        R_TBFLAG_A64_TCMA_SHIFT = 16
    cdef enum pxdgen_anon_toplevel_493:
        R_TBFLAG_A64_TCMA_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_494:
        R_TBFLAG_A64_TCMA_MASK = 196608
    cdef enum pxdgen_anon_toplevel_495:
        R_TBFLAG_A64_MTE_ACTIVE_SHIFT = 18
    cdef enum pxdgen_anon_toplevel_496:
        R_TBFLAG_A64_MTE_ACTIVE_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_497:
        R_TBFLAG_A64_MTE_ACTIVE_MASK = 262144
    cdef enum pxdgen_anon_toplevel_498:
        R_TBFLAG_A64_MTE0_ACTIVE_SHIFT = 19
    cdef enum pxdgen_anon_toplevel_499:
        R_TBFLAG_A64_MTE0_ACTIVE_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_500:
        R_TBFLAG_A64_MTE0_ACTIVE_MASK = 524288
    cdef enum pxdgen_anon_toplevel_501:
        R_TBFLAG_A64_SMEEXC_EL_SHIFT = 20
    cdef enum pxdgen_anon_toplevel_502:
        R_TBFLAG_A64_SMEEXC_EL_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_503:
        R_TBFLAG_A64_SMEEXC_EL_MASK = 3145728
    cdef enum pxdgen_anon_toplevel_504:
        R_TBFLAG_A64_PSTATE_SM_SHIFT = 22
    cdef enum pxdgen_anon_toplevel_505:
        R_TBFLAG_A64_PSTATE_SM_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_506:
        R_TBFLAG_A64_PSTATE_SM_MASK = 4194304
    cdef enum pxdgen_anon_toplevel_507:
        R_TBFLAG_A64_PSTATE_ZA_SHIFT = 23
    cdef enum pxdgen_anon_toplevel_508:
        R_TBFLAG_A64_PSTATE_ZA_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_509:
        R_TBFLAG_A64_PSTATE_ZA_MASK = 8388608
    cdef enum pxdgen_anon_toplevel_510:
        R_TBFLAG_A64_SVL_SHIFT = 24
    cdef enum pxdgen_anon_toplevel_511:
        R_TBFLAG_A64_SVL_LENGTH = 4
    cdef enum pxdgen_anon_toplevel_512:
        R_TBFLAG_A64_SVL_MASK = 251658240
    cdef enum pxdgen_anon_toplevel_513:
        R_TBFLAG_A64_SME_TRAP_NONSTREAMING_SHIFT = 28
    cdef enum pxdgen_anon_toplevel_514:
        R_TBFLAG_A64_SME_TRAP_NONSTREAMING_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_515:
        R_TBFLAG_A64_SME_TRAP_NONSTREAMING_MASK = 268435456
    cdef enum pxdgen_anon_toplevel_516:
        R_TBFLAG_A64_TRAP_ERET_SHIFT = 29
    cdef enum pxdgen_anon_toplevel_517:
        R_TBFLAG_A64_TRAP_ERET_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_518:
        R_TBFLAG_A64_TRAP_ERET_MASK = 536870912
    cdef enum pxdgen_anon_toplevel_519:
        R_TBFLAG_A64_NAA_SHIFT = 30
    cdef enum pxdgen_anon_toplevel_520:
        R_TBFLAG_A64_NAA_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_521:
        R_TBFLAG_A64_NAA_MASK = 1073741824
    cdef enum pxdgen_anon_toplevel_522:
        R_TBFLAG_A64_ATA0_SHIFT = 31
    cdef enum pxdgen_anon_toplevel_523:
        R_TBFLAG_A64_ATA0_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_524:
        R_TBFLAG_A64_ATA0_MASK = 2147483648
    cdef enum pxdgen_anon_toplevel_525:
        R_TBFLAG_A64_NV_SHIFT = 32
    cdef enum pxdgen_anon_toplevel_526:
        R_TBFLAG_A64_NV_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_527:
        R_TBFLAG_A64_NV_MASK = 4294967296
    cdef enum pxdgen_anon_toplevel_528:
        R_TBFLAG_A64_NV1_SHIFT = 33
    cdef enum pxdgen_anon_toplevel_529:
        R_TBFLAG_A64_NV1_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_530:
        R_TBFLAG_A64_NV1_MASK = 8589934592
    cdef enum pxdgen_anon_toplevel_531:
        R_TBFLAG_A64_NV2_SHIFT = 34
    cdef enum pxdgen_anon_toplevel_532:
        R_TBFLAG_A64_NV2_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_533:
        R_TBFLAG_A64_NV2_MASK = 17179869184
    cdef enum pxdgen_anon_toplevel_534:
        R_TBFLAG_A64_E2H_SHIFT = 35
    cdef enum pxdgen_anon_toplevel_535:
        R_TBFLAG_A64_E2H_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_536:
        R_TBFLAG_A64_E2H_MASK = 34359738368
    cdef enum pxdgen_anon_toplevel_537:
        R_TBFLAG_A64_NV2_MEM_BE_SHIFT = 36
    cdef enum pxdgen_anon_toplevel_538:
        R_TBFLAG_A64_NV2_MEM_BE_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_539:
        R_TBFLAG_A64_NV2_MEM_BE_MASK = 68719476736
    cdef enum pxdgen_anon_toplevel_540:
        R_TBFLAG_A64_AH_SHIFT = 37
    cdef enum pxdgen_anon_toplevel_541:
        R_TBFLAG_A64_AH_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_542:
        R_TBFLAG_A64_AH_MASK = 137438953472
    cdef enum pxdgen_anon_toplevel_543:
        R_TBFLAG_A64_NEP_SHIFT = 38
    cdef enum pxdgen_anon_toplevel_544:
        R_TBFLAG_A64_NEP_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_545:
        R_TBFLAG_A64_NEP_MASK = 274877906944
    cdef enum pxdgen_anon_toplevel_546:
        R_TBFLAG_A64_ZT0EXC_EL_SHIFT = 39
    cdef enum pxdgen_anon_toplevel_547:
        R_TBFLAG_A64_ZT0EXC_EL_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_548:
        R_TBFLAG_A64_ZT0EXC_EL_MASK = 1649267441664
    cdef enum pxdgen_anon_toplevel_549:
        R_TBFLAG_A64_GCS_EN_SHIFT = 41
    cdef enum pxdgen_anon_toplevel_550:
        R_TBFLAG_A64_GCS_EN_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_551:
        R_TBFLAG_A64_GCS_EN_MASK = 2199023255552
    cdef enum pxdgen_anon_toplevel_552:
        R_TBFLAG_A64_GCS_RVCEN_SHIFT = 42
    cdef enum pxdgen_anon_toplevel_553:
        R_TBFLAG_A64_GCS_RVCEN_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_554:
        R_TBFLAG_A64_GCS_RVCEN_MASK = 4398046511104
    cdef enum pxdgen_anon_toplevel_555:
        R_TBFLAG_A64_GCSSTR_EL_SHIFT = 43
    cdef enum pxdgen_anon_toplevel_556:
        R_TBFLAG_A64_GCSSTR_EL_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_557:
        R_TBFLAG_A64_GCSSTR_EL_MASK = 26388279066624
    cdef enum pxdgen_anon_toplevel_558:
        R_TBFLAG_A64_FPMR_EL_SHIFT = 45
    cdef enum pxdgen_anon_toplevel_559:
        R_TBFLAG_A64_FPMR_EL_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_560:
        R_TBFLAG_A64_FPMR_EL_MASK = 105553116266496
    cdef enum pxdgen_anon_toplevel_561:
        R_TBFLAG_A64_MTE_STORE_ONLY_SHIFT = 47
    cdef enum pxdgen_anon_toplevel_562:
        R_TBFLAG_A64_MTE_STORE_ONLY_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_563:
        R_TBFLAG_A64_MTE_STORE_ONLY_MASK = 140737488355328
    cdef enum pxdgen_anon_toplevel_564:
        R_TBFLAG_A64_MTE0_STORE_ONLY_SHIFT = 48
    cdef enum pxdgen_anon_toplevel_565:
        R_TBFLAG_A64_MTE0_STORE_ONLY_LENGTH = 1
    cdef enum pxdgen_anon_toplevel_566:
        R_TBFLAG_A64_MTE0_STORE_ONLY_MASK = 281474976710656
    cdef enum pxdgen_anon_toplevel_567:
        R_TBFLAG_A64_MTX_SHIFT = 49
    cdef enum pxdgen_anon_toplevel_568:
        R_TBFLAG_A64_MTX_LENGTH = 2
    cdef enum pxdgen_anon_toplevel_569:
        R_TBFLAG_A64_MTX_MASK = 1688849860263936
    cdef enum pxdgen_anon_toplevel_570:
        QEMU_PSCI_CONDUIT_DISABLED = 0
        QEMU_PSCI_CONDUIT_SMC = 1
        QEMU_PSCI_CONDUIT_HVC = 2
    ctypedef struct GDBFeature:
        pass
    # ctypedef GDBFeature GDBFeature
    ctypedef struct ARMMMUFaultInfo:
        pass
    ctypedef struct NVICState:
        pass
    ctypedef struct GICv5PendingIrq:
        pass
    # ctypedef GICv5PendingIrq GICv5PendingIrq
    ctypedef struct ARMVectorReg:
        pass
    # ctypedef ARMVectorReg ARMVectorReg
    ctypedef struct ARMPredicateReg:
        pass
    # ctypedef ARMPredicateReg ARMPredicateReg
    ctypedef struct float_status:
        pass
    # ctypedef float_status float_status
    ctypedef struct CPUBreakpoint:
        pass
    ctypedef struct CPUWatchpoint:
        pass
    ctypedef struct struct (unnamed at @QEMU_SRC@/target/arm/cpu.h:775:5):
        pass
    ctypedef struct arm_boot_info:
        pass
    ctypedef ArchCPU ARMCPU
    ctypedef struct ARMISARegisters:
        pass
    ctypedef struct CPUState:
        pass
    # ctypedef CPUState CPUState
    ctypedef struct _GHashTable:
        pass
    ctypedef _GHashTable GHashTable
    ctypedef struct QEMUTimer:
        pass
    # ctypedef QEMUTimer QEMUTimer
    ctypedef struct IRQState:
        pass
    ctypedef IRQState* qemu_irq
    ctypedef struct MemoryRegion:
        pass
    # ctypedef MemoryRegion MemoryRegion
    ctypedef struct Object:
        pass
    # ctypedef Object Object
    cdef enum OnOffAuto:
        pass
    # ctypedef OnOffAuto OnOffAuto
    ctypedef struct Error:
        pass
    # ctypedef Error Error
    ctypedef struct ARMCPRegMigTolerance:
        pass
    ctypedef struct ObjectClass:
        pass
    # ctypedef ObjectClass ObjectClass
    ctypedef struct CPUClass:
        pass
    # ctypedef CPUClass CPUClass
    ctypedef struct DeviceState:
        pass
    # ctypedef DeviceState DeviceState
    ctypedef void (*DeviceRealize)(DeviceState*, Error**)
    ctypedef struct ResettablePhases:
        pass
    # ctypedef ResettablePhases ResettablePhases
    ctypedef struct VMStateDescription:
        pass
    # ctypedef VMStateDescription VMStateDescription
    ctypedef struct AddressSpace:
        pass
    # ctypedef AddressSpace AddressSpace
    cdef enum ARMSecuritySpace:
        pass
    # ctypedef ARMSecuritySpace ARMSecuritySpace
    ctypedef struct _GByteArray:
        pass
    ctypedef _GByteArray GByteArray
    ctypedef int (*WriteCoreDumpFunction)(const void*, size_t, void*)
    ctypedef struct DumpState:
        pass
    # ctypedef DumpState DumpState
    cdef enum ARMMMUIdx:
        pass
    # ctypedef ARMMMUIdx ARMMMUIdx
    ctypedef struct MemTxAttrs:
        pass
    # ctypedef MemTxAttrs MemTxAttrs
    const char* arm_exception_name(int)
    ctypedef struct pxdgen_anon_pxdgen_anon_DynamicGDBFeatureInfo_0_0:
        uint32_t* keys
    cdef union pxdgen_anon_DynamicGDBFeatureInfo_0:
        pxdgen_anon_pxdgen_anon_DynamicGDBFeatureInfo_0_0 cpregs
    ctypedef struct DynamicGDBFeatureInfo:
        GDBFeature desc
        pxdgen_anon_DynamicGDBFeatureInfo_0 data
    # ctypedef DynamicGDBFeatureInfo DynamicGDBFeatureInfo
    ctypedef struct ARMGenericTimer:
        uint64_t cval
        uint64_t ctl
    # ctypedef ARMGenericTimer ARMGenericTimer
    ctypedef struct ARMPACKey:
        uint64_t lo
        uint64_t hi
    # ctypedef ARMPACKey ARMPACKey
    ctypedef struct CPUARMTBFlags:
        uint32_t flags
        uint64_t flags2
    # ctypedef CPUARMTBFlags CPUARMTBFlags
    # ctypedef ARMMMUFaultInfo ARMMMUFaultInfo
    # ctypedef NVICState NVICState
    cdef enum ARMFPStatusFlavour:
        FPST_A32 = 0
        FPST_A64 = 1
        FPST_A32_F16 = 2
        FPST_A64_F16 = 3
        FPST_AH = 4
        FPST_AH_F16 = 5
        FPST_ZA = 6
        FPST_ZA_F16 = 7
        FPST_STD = 8
        FPST_STD_F16 = 9
    # ctypedef ARMFPStatusFlavour ARMFPStatusFlavour
    cdef enum ARMHaltReason:
        NOT_HALTED = 0
        HALT_PSCI = 1
        HALT_WFI = 2
        HALT_WFE = 3
    # ctypedef ARMHaltReason ARMHaltReason
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_0_0:
        uint64_t _unused_csselr0
        uint64_t csselr_ns
        uint64_t _unused_csselr1
        uint64_t csselr_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_0:
        uint64_t csselr_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_1_0:
        uint64_t _unused_sctlr
        uint64_t sctlr_ns
        uint64_t hsctlr
        uint64_t sctlr_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_1:
        uint64_t sctlr_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_2_0:
        uint64_t _unused_ttbr0_0
        uint64_t ttbr0_ns
        uint64_t _unused_ttbr0_1
        uint64_t ttbr0_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_2:
        uint64_t ttbr0_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_3_0:
        uint64_t _unused_ttbr1_0
        uint64_t ttbr1_ns
        uint64_t _unused_ttbr1_1
        uint64_t ttbr1_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_3:
        uint64_t ttbr1_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_4_0:
        uint64_t dacr_ns
        uint64_t dacr_s
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_4_1:
        uint64_t dacr32_el2
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_4:
        pass
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_5_0:
        uint64_t ifsr_ns
        uint64_t ifsr_s
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_5_1:
        uint64_t ifsr32_el2
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_5:
        pass
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_6_0:
        uint64_t _unused_dfsr
        uint64_t dfsr_ns
        uint64_t hsr
        uint64_t dfsr_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_6:
        uint64_t esr_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_7_0:
        uint64_t _unused_far0
        uint32_t dfar_ns
        uint32_t ifar_ns
        uint32_t dfar_s
        uint32_t ifar_s
        uint64_t _unused_far3
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_7:
        uint64_t far_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_8_0:
        uint64_t _unused_par_0
        uint64_t par_ns
        uint64_t _unused_par_1
        uint64_t par_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_8:
        uint64_t par_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_9_0:
        uint64_t _unused_mair_0
        uint32_t mair0_ns
        uint32_t mair1_ns
        uint64_t _unused_mair_1
        uint32_t mair0_s
        uint32_t mair1_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_9:
        uint64_t mair_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_10_0:
        uint64_t _unused_vbar
        uint64_t vbar_ns
        uint64_t hvbar
        uint64_t vbar_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_10:
        uint64_t vbar_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_CPUArchState_0_11:
        uint32_t fcseidr_ns
        uint32_t fcseidr_s
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_12_0:
        uint64_t _unused_contextidr_0
        uint64_t contextidr_ns
        uint64_t _unused_contextidr_1
        uint64_t contextidr_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_12:
        uint64_t contextidr_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_13_0:
        uint64_t tpidrurw_ns
        uint64_t tpidrprw_ns
        uint64_t htpidr
        uint64_t _tpidr_el3
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_13:
        uint64_t tpidr_el[4]
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_14:
        uint64_t tpidruro_ns
        uint64_t tpidrro_el[1]
    ctypedef struct pxdgen_anon_CPUArchState_0:
        uint32_t c0_cpuid
        uint64_t sctlr2_el[4]
        uint64_t vsctlr
        uint64_t cpacr_el1
        uint64_t cptr_el[4]
        uint64_t sder
        uint32_t nsacr
        uint64_t vttbr_el2
        uint64_t vsttbr_el2
        uint64_t tcr_el[4]
        uint64_t tcr2_el[3]
        uint64_t vtcr_el2
        uint64_t vstcr_el2
        uint64_t pir_el[4]
        uint64_t pire0_el2
        uint64_t s2pir_el2
        uint32_t c2_data
        uint32_t c2_insn
        uint32_t pmsav5_data_ap
        uint32_t pmsav5_insn_ap
        uint64_t hcr_el2
        uint64_t hcrx_el2
        uint64_t scr_el3
        uint32_t c6_region[8]
        uint64_t hpfar_el2
        uint64_t hstr_el2
        uint32_t c9_insn
        uint32_t c9_data
        uint64_t c9_pmcr
        uint64_t c9_pmcnten
        uint64_t c9_pmovsr
        uint64_t c9_pmuserenr
        uint64_t c9_pmselr
        uint64_t c9_pminten
        uint64_t mair2_el[4]
        uint32_t mvbar
        uint64_t rvbar
        uint64_t tpidr2_el0
        uint64_t tpidrurw_s
        uint64_t tpidrprw_s
        uint64_t tpidruro_s
        uint64_t c14_cntfrq
        uint64_t c14_cntkctl
        uint64_t cnthctl_el2
        uint64_t cntvoff_el2
        uint64_t cntpoff_el2
        ARMGenericTimer c14_timer[7]
        uint32_t c15_ticonfig
        uint32_t c15_i_max
        uint32_t c15_i_min
        uint32_t c15_threadid
        uint32_t c15_config_base_address
        uint32_t c15_diagnostic
        uint32_t c15_power_diagnostic
        uint32_t c15_power_control
        uint64_t dbgbvr[16]
        uint64_t dbgbcr[16]
        uint64_t dbgwvr[16]
        uint64_t dbgwcr[16]
        uint64_t dbgclaim
        uint64_t mdscr_el1
        uint64_t oslsr_el1
        uint64_t osdlr_el1
        uint64_t mdcr_el2
        uint64_t mdcr_el3
        uint64_t c15_ccnt
        uint64_t c15_ccnt_delta
        uint64_t c14_pmevcntr[31]
        uint64_t c14_pmevcntr_delta[31]
        uint64_t c14_pmevtyper[31]
        uint64_t pmccfiltr_el0
        uint64_t vpidr_el2
        uint64_t vmpidr_el2
        uint64_t tfsr_el[4]
        uint64_t gcr_el1
        uint64_t rgsr_el1
        uint64_t disr_el1
        uint64_t vdisr_el2
        uint64_t vsesr_el2
        uint64_t fgt_read[2]
        uint64_t fgt_write[3]
        uint64_t fgt_exec[1]
        uint64_t gpccr_el3
        uint64_t gptbr_el3
        uint64_t gpcbw_el3
        uint64_t mfar_el3
        uint64_t vncr_el2
        uint64_t gcscr_el[4]
        uint64_t gcspr_el[4]
        uint64_t mecid_p0_el2
        uint64_t mecid_a0_el2
        uint64_t mecid_p1_el2
        uint64_t mecid_a1_el2
        uint64_t mecid_rl_a_el3
        uint64_t vmecid_p_el2
        uint64_t vmecid_a_el2
    ctypedef struct pxdgen_anon_CPUArchState_1:
        uint64_t icc_icsr_el1
        uint64_t icc_apr[4]
        uint64_t icc_cr0[4]
        uint64_t icc_pcr[4]
        uint64_t ppi_active[2]
        uint64_t ppi_hm[2]
        uint64_t ppi_pend[2]
        uint64_t ppi_enable[2]
        uint64_t ppi_priority[16]
        GICv5PendingIrq ppi_hppi[4]
    ctypedef struct pxdgen_anon_CPUArchState_2:
        uint32_t other_sp
        uint32_t other_ss_msp
        uint32_t other_ss_psp
        uint32_t vecbase[2]
        uint32_t basepri[2]
        uint32_t control[2]
        uint32_t ccr[2]
        uint32_t cfsr[2]
        uint32_t hfsr
        uint32_t dfsr
        uint32_t sfsr
        uint32_t mmfar[2]
        uint32_t bfar
        uint32_t sfar
        unsigned int mpu_ctrl[2]
        int exception
        uint32_t primask[2]
        uint32_t faultmask[2]
        uint32_t aircr
        uint32_t secure
        uint32_t csselr[2]
        uint32_t scr[2]
        uint32_t msplim[2]
        uint32_t psplim[2]
        uint32_t fpcar[2]
        uint32_t fpccr[2]
        uint32_t fpdscr[2]
        uint32_t cpacr[2]
        uint32_t nsacr
        uint32_t ltpsize
        uint32_t vpr
    ctypedef struct pxdgen_anon_CPUArchState_3:
        uint64_t syndrome
        uint64_t vaddress
        uint32_t fsr
        uint32_t target_el
    ctypedef struct pxdgen_anon_CPUArchState_4:
        uint8_t pending
        uint8_t has_esr
        uint64_t esr
    ctypedef struct pxdgen_anon_CPUArchState_5:
        ARMVectorReg zregs[32]
        ARMPredicateReg pregs[17]
        ARMPredicateReg preg_tmp
        uint32_t qc[4]
        int vec_len
        int vec_stride
        uint64_t fpsr
        uint64_t fpcr
        uint64_t fpmr
        uint32_t xregs[16]
        float_status fp_status[10]
        uint64_t zcr_el[4]
        uint64_t smcr_el[4]
    ctypedef struct pxdgen_anon_CPUArchState_6:
        ARMPACKey apia
        ARMPACKey apib
        ARMPACKey apda
        ARMPACKey apdb
        ARMPACKey apga
    ctypedef struct pxdgen_anon_CPUArchState_7:
        uint64_t zt0[8]
        ARMVectorReg za[256]
    ctypedef struct pxdgen_anon_CPUArchState_8:
        pass
    ctypedef struct pxdgen_anon_CPUArchState_9:
        uint32_t* drbar
        uint32_t* drsr
        uint32_t* dracr
        uint32_t rnr[2]
    ctypedef struct pxdgen_anon_CPUArchState_10:
        uint32_t* rbar[2]
        uint32_t* rlar[2]
        uint32_t* hprbar
        uint32_t* hprlar
        uint32_t mair0[2]
        uint32_t mair1[2]
        uint32_t hprselr
    ctypedef struct pxdgen_anon_CPUArchState_11:
        uint32_t* rbar
        uint32_t* rlar
        uint32_t rnr
        uint32_t ctrl
    ctypedef struct pxdgen_anon_CPUArchState_12:
        void* gicv5state
        uint64_t iaffid
        uint32_t cpuidx
    ctypedef struct CPUArchState:
        uint32_t regs[16]
        uint64_t xregs[32]
        uint64_t pc
        uint64_t pstate
        bint aarch64
        bint thumb
        CPUARMTBFlags hflags
        uint32_t uncached_cpsr
        uint32_t spsr
        uint64_t banked_spsr[8]
        uint32_t banked_r13[8]
        uint32_t banked_r14[8]
        uint32_t usr_regs[5]
        uint32_t fiq_regs[5]
        uint32_t CF
        uint32_t VF
        uint32_t NF
        uint32_t ZF
        uint32_t QF
        uint32_t GE
        uint32_t condexec_bits
        uint32_t btype
        uint64_t daif
        uint64_t svcr
        uint64_t elr_el[4]
        uint64_t sp_el[4]
        pxdgen_anon_CPUArchState_0 cp15
        pxdgen_anon_CPUArchState_1 gicv5_cpuif
        pxdgen_anon_CPUArchState_2 v7m
        pxdgen_anon_CPUArchState_3 exception
        pxdgen_anon_CPUArchState_4 serror
        uint8_t ext_dabt_raised
        uint32_t irq_line_state
        uint32_t teecr
        uint32_t teehbr
        pxdgen_anon_CPUArchState_5 vfp
        uint64_t exclusive_addr
        uint64_t exclusive_val
        uint64_t exclusive_high
        pxdgen_anon_CPUArchState_6 keys
        uint64_t scxtnum_el[4]
        pxdgen_anon_CPUArchState_7 za_state
        CPUBreakpoint* cpu_breakpoint[16]
        CPUWatchpoint* cpu_watchpoint[16]
        ARMMMUFaultInfo* tlb_fi
        ARMHaltReason halt_reason
        bint event_register
        pxdgen_anon_CPUArchState_8 end_reset_fields
        uint64_t features
        pxdgen_anon_CPUArchState_9 pmsav7
        pxdgen_anon_CPUArchState_10 pmsav8
        pxdgen_anon_CPUArchState_11 sau
        NVICState* nvic
        CPUArchState.arm_boot_info* boot_info
        void* gicv3state
        pxdgen_anon_CPUArchState_12 gicv5
    ctypedef CPUArchState CPUARMState
    void set_feature(CPUARMState*, int)
    void unset_feature(CPUARMState*, int)
    ctypedef void ARMELChangeHookFn(ARMCPU*, void*)
    # ctypedef ARMELChangeHook ARMELChangeHook
    ctypedef struct pxdgen_anon_ARMELChangeHook_0:
        ARMELChangeHook* le_next
        ARMELChangeHook** le_prev
    ctypedef struct ARMELChangeHook:
        ARMELChangeHookFn* hook
        void* opaque
        pxdgen_anon_ARMELChangeHook_0 node
    cdef enum ARMPSCIState:
        PSCI_ON = 0
        PSCI_OFF = 1
        PSCI_ON_PENDING = 2
    # ctypedef ARMPSCIState ARMPSCIState
    # ctypedef ARMISARegisters ARMISARegisters
    ctypedef struct ARMVQMap:
        uint32_t map
        uint32_t init
        uint32_t supported
    # ctypedef ARMVQMap ARMVQMap
    ctypedef struct pxdgen_anon_ArchCPU_0:
        ARMELChangeHook* lh_first
    ctypedef struct pxdgen_anon_ArchCPU_1:
        ARMELChangeHook* lh_first
    ctypedef struct pxdgen_anon_ArchCPU_2:
        ArchCPU.struct (unnamed at @QEMU_SRC@/target/arm/cpu.h:1184:5).ARMCPRegMigTolerance* lh_first
    ctypedef struct ArchCPU:
        CPUState parent_obj
        CPUARMState env
        GHashTable* cp_regs
        uint64_t* cpreg_indexes
        uint64_t* cpreg_values
        int32_t cpreg_array_len
        uint64_t* cpreg_vmstate_indexes
        uint64_t* cpreg_vmstate_values
        int32_t cpreg_vmstate_array_len
        DynamicGDBFeatureInfo dyn_sysreg_feature
        DynamicGDBFeatureInfo dyn_svereg_feature
        DynamicGDBFeatureInfo dyn_smereg_feature
        DynamicGDBFeatureInfo dyn_m_systemreg_feature
        DynamicGDBFeatureInfo dyn_m_secextreg_feature
        DynamicGDBFeatureInfo dyn_tls_feature
        QEMUTimer* gt_timer[7]
        QEMUTimer* pmu_timer
        QEMUTimer* wfxt_timer
        qemu_irq gt_timer_outputs[7]
        qemu_irq gicv3_maintenance_interrupt
        qemu_irq pmu_interrupt
        MemoryRegion* secure_memory
        MemoryRegion* tag_memory
        MemoryRegion* secure_tag_memory
        Object* idau
        const char* dtb_compatible
        uint32_t psci_version
        ARMPSCIState power_state
        bint has_el2
        bint has_el3
        bint has_pmu
        bint has_vfp
        bint has_vfp_d32
        bint has_neon
        bint has_dsp
        bint has_gcie
        bint has_mpu
        bint kvm_mte
        uint32_t pmsav7_dregion
        uint32_t pmsav8r_hdregion
        uint32_t sau_sregion
        uint32_t psci_conduit
        uint32_t init_svtor
        uint32_t init_nsvtor
        uint32_t kvm_target
        uint32_t kvm_init_features[7]
        bint kvm_adjvtime
        bint kvm_vtime_dirty
        uint64_t kvm_vtime
        OnOffAuto kvm_steal_time
        bint mp_is_up
        Error* host_cpu_probe_err
        bint backcompat_cntfrq
        bint backcompat_pauth_default_use_qarma5
        int32_t core_count
        ctypedef struct ARMISARegisters:
            uint32_t mvfr0
            uint32_t mvfr1
            uint32_t mvfr2
            uint32_t dbgdidr
            uint32_t dbgdevid
            uint32_t dbgdevid1
            uint64_t reset_pmcr_el0
            uint64_t idregs[63]
        ArchCPU.ARMISARegisters isar
        uint32_t reset_fpsid
        uint64_t ctr
        uint32_t reset_sctlr
        uint64_t pmceid0
        uint64_t pmceid1
        uint64_t mp_affinity
        uint64_t reset_cbar
        uint32_t reset_auxcr
        bint reset_hivecs
        uint8_t reset_l0gptsz
        bint prop_pauth
        bint prop_pauth_impdef
        bint prop_pauth_qarma3
        bint prop_pauth_qarma5
        bint prop_lpa2
        bint secure_banked_regs_ok
        uint8_t gm_blocksize
        uint64_t rvbar_prop
        int gic_num_lrs
        int gic_vpribits
        int gic_vprebits
        int gic_pribits
        bint cfgend
        pxdgen_anon_ArchCPU_0 pre_el_change_hooks
        pxdgen_anon_ArchCPU_1 el_change_hooks
        pxdgen_anon_ArchCPU_2 cpreg_mig_tolerances
        int32_t node_id
        uint8_t device_irq_level
        uint32_t sve_max_vq
        uint32_t sme_max_vq
        ARMVQMap sve_vq
        ARMVQMap sme_vq
        uint64_t gt_cntfrq_hz
    ctypedef struct ARMCPUInfo:
        const char* name
        const char* deprecation_note
        void (*initfn)(Object*)
        void (*class_init)(ObjectClass*, const void*)
    # ctypedef ARMCPUInfo ARMCPUInfo
    ctypedef struct ARMCPUClass:
        CPUClass parent_class
        ARMCPUInfo* info
        DeviceRealize parent_realize
        ResettablePhases parent_phases
    uint8_t get_dczid_bs(ARMCPU*)
    void set_dczid_bs(ARMCPU*, uint8_t)
    void arm_gt_ptimer_cb(void*)
    void arm_gt_vtimer_cb(void*)
    void arm_gt_htimer_cb(void*)
    void arm_gt_stimer_cb(void*)
    void arm_gt_hvtimer_cb(void*)
    void arm_gt_sel2timer_cb(void*)
    void arm_gt_sel2vtimer_cb(void*)
    unsigned int gt_cntfrq_period_ns(ARMCPU*)
    void gt_rme_post_el_change(ARMCPU*, void*)
    uint64_t arm_build_mp_affinity(int, uint8_t)
    extern VMStateDescription vmstate_arm_cpu
    void arm_cpu_do_interrupt(CPUState*)
    void arm_v7m_cpu_do_interrupt(CPUState*)
    ctypedef struct ARMGranuleProtectionConfig:
        uint64_t gpccr
        uint64_t gpcbw
        uint64_t gptbr
        uint8_t parange
        bint support_sel2
        AddressSpace* gpt_as
    # ctypedef ARMGranuleProtectionConfig ARMGranuleProtectionConfig
    bint arm_granule_protection_check(ARMGranuleProtectionConfig, uint64_t, ARMSecuritySpace, ARMSecuritySpace, ARMMMUFaultInfo*)
    int arm_cpu_gdb_read_register(CPUState*, GByteArray*, int)
    int arm_cpu_gdb_write_register(CPUState*, uint8_t*, int)
    int arm_cpu_write_elf64_note(WriteCoreDumpFunction, CPUState*, int, DumpState*)
    int arm_cpu_write_elf32_note(WriteCoreDumpFunction, CPUState*, int, DumpState*)
    void arm_emulate_firmware_reset(CPUState*, int)
    int aarch64_cpu_gdb_read_register(CPUState*, GByteArray*, int)
    int aarch64_cpu_gdb_write_register(CPUState*, uint8_t*, int)
    void aarch64_sve_narrow_vq(CPUARMState*, unsigned int)
    void aarch64_sve_change_el(CPUARMState*, int, int, bint)
    void aarch64_set_svcr(CPUARMState*, uint64_t, uint64_t)
    uint64_t* sve_bswap64(uint64_t*, uint64_t*, int)
    void aarch64_sync_32_to_64(CPUARMState*)
    void aarch64_sync_64_to_32(CPUARMState*)
    int fp_exception_el(CPUARMState*, int)
    int sve_exception_el(CPUARMState*, int)
    int sme_exception_el(CPUARMState*, int)
    uint32_t sve_vqm1_for_el_sm(CPUARMState*, int, bint)
    uint32_t sve_vqm1_for_el(CPUARMState*, int)
    bint is_a64(CPUARMState*)
    void pmu_op_start(CPUARMState*)
    void pmu_op_finish(CPUARMState*)
    void arm_pmu_timer_cb(void*)
    void pmu_pre_el_change(ARMCPU*, void*)
    void pmu_post_el_change(ARMCPU*, void*)
    void pmu_init(ARMCPU*)
    void write_v7m_exception(CPUARMState*, uint32_t)
    unsigned int aarch64_pstate_mode(unsigned int, bint)
    uint64_t pstate_read(CPUARMState*)
    void pstate_write(CPUARMState*, uint64_t)
    uint32_t cpsr_read(CPUARMState*)
    cdef enum CPSRWriteType:
        CPSRWriteByInstr = 0
        CPSRWriteExceptionReturn = 1
        CPSRWriteRaw = 2
        CPSRWriteByGDBStub = 3
    # ctypedef CPSRWriteType CPSRWriteType
    void cpsr_write(CPUARMState*, uint32_t, uint32_t, CPSRWriteType)
    uint32_t xpsr_read(CPUARMState*)
    void xpsr_write(CPUARMState*, uint32_t, uint32_t)
    uint32_t vfp_get_fpscr(CPUARMState*)
    void vfp_set_fpscr(CPUARMState*, uint32_t)
    uint32_t vfp_get_fpsr(CPUARMState*)
    uint32_t vfp_get_fpcr(CPUARMState*)
    void vfp_set_fpsr(CPUARMState*, uint32_t)
    void vfp_set_fpcr(CPUARMState*, uint32_t)
    cdef enum arm_cpu_mode:
        ARM_CPU_MODE_USR = 16
        ARM_CPU_MODE_FIQ = 17
        ARM_CPU_MODE_IRQ = 18
        ARM_CPU_MODE_SVC = 19
        ARM_CPU_MODE_MON = 22
        ARM_CPU_MODE_ABT = 23
        ARM_CPU_MODE_HYP = 26
        ARM_CPU_MODE_UND = 27
        ARM_CPU_MODE_SYS = 31
    cdef enum arm_features:
        ARM_FEATURE_AUXCR = 0
        ARM_FEATURE_V6 = 1
        ARM_FEATURE_V6K = 2
        ARM_FEATURE_V7 = 3
        ARM_FEATURE_THUMB2 = 4
        ARM_FEATURE_PMSA = 5
        ARM_FEATURE_NEON = 6
        ARM_FEATURE_M = 7
        ARM_FEATURE_OMAPCP = 8
        ARM_FEATURE_THUMB2EE = 9
        ARM_FEATURE_V7MP = 10
        ARM_FEATURE_V7VE = 11
        ARM_FEATURE_V4T = 12
        ARM_FEATURE_V5 = 13
        ARM_FEATURE_STRONGARM = 14
        ARM_FEATURE_VAPA = 15
        ARM_FEATURE_GENERIC_TIMER = 16
        ARM_FEATURE_MVFR = 17
        ARM_FEATURE_DUMMY_C15_REGS = 18
        ARM_FEATURE_CACHE_TEST_CLEAN = 19
        ARM_FEATURE_CACHE_DIRTY_REG = 20
        ARM_FEATURE_CACHE_BLOCK_OPS = 21
        ARM_FEATURE_MPIDR = 22
        ARM_FEATURE_LPAE = 23
        ARM_FEATURE_V8 = 24
        ARM_FEATURE_AARCH64 = 25
        ARM_FEATURE_CBAR = 26
        ARM_FEATURE_CBAR_RO = 27
        ARM_FEATURE_EL2 = 28
        ARM_FEATURE_EL3 = 29
        ARM_FEATURE_THUMB_DSP = 30
        ARM_FEATURE_PMU = 31
        ARM_FEATURE_VBAR = 32
        ARM_FEATURE_M_SECURITY = 33
        ARM_FEATURE_M_MAIN = 34
        ARM_FEATURE_M_UNPRIV = 35
        ARM_FEATURE_V8_1M = 36
        ARM_FEATURE_BACKCOMPAT_CNTFRQ = 37
        ARM_FEATURE_NEON_TRAPS = 38
        ARM_FEATURE_D32DIS = 39
    int arm_feature(CPUARMState*, int)
    void arm_cpu_finalize_features(ARMCPU*, Error**)
    ARMSecuritySpace arm_security_space_below_el3(CPUARMState*)
    bint arm_is_secure_below_el3(CPUARMState*)
    bint arm_is_el3_or_mon(CPUARMState*)
    ARMSecuritySpace arm_security_space(CPUARMState*)
    bint arm_is_secure(CPUARMState*)
    bint arm_is_el2_enabled_secstate(CPUARMState*, ARMSecuritySpace)
    bint arm_is_el2_enabled(CPUARMState*)
    uint64_t arm_hcr_el2_eff_secstate(CPUARMState*, ARMSecuritySpace)
    uint64_t arm_hcr_el2_eff(CPUARMState*)
    uint64_t arm_hcr_el2_nvx_eff(CPUARMState*)
    uint64_t arm_hcrx_el2_eff(CPUARMState*)
    bint access_secure_reg(CPUARMState*)
    uint32_t arm_phys_excp_target_el(CPUState*, uint32_t, uint32_t, bint)
    int arm_highest_el(CPUARMState*)
    bint arm_v7m_is_handler_mode(CPUARMState*)
    bint write_list_to_cpustate(ARMCPU*)
    bint write_cpustate_to_list(ARMCPU*, bint)
    cdef enum ARMASIdx:
        ARMASIdx_NS = 0
        ARMASIdx_S = 1
        ARMASIdx_TagNS = 2
        ARMASIdx_TagS = 3
        ARMASIdx_MAX = 3
    # ctypedef ARMASIdx ARMASIdx
    ARMMMUIdx arm_space_to_phys(ARMSecuritySpace)
    ARMSecuritySpace arm_phys_to_space(ARMMMUIdx)
    bint arm_v7m_csselr_razwi(ARMCPU*)
    bint arm_sctlr_b(CPUARMState*)
    uint64_t arm_sctlr(CPUARMState*, int)
    int sve_vq(CPUARMState*)
    int sme_vq(CPUARMState*)
    bint bswap_code(bint)
    int arm_asidx_from_attrs(CPUState*, MemTxAttrs)
    AddressSpace* arm_addressspace(CPUState*, MemTxAttrs)
    void arm_register_pre_el_change_hook(ARMCPU*, ARMELChangeHookFn*, void*)
    void arm_register_el_change_hook(ARMCPU*, ARMELChangeHookFn*, void*)
    void arm_rebuild_hflags(CPUARMState*)
    uint64_t* aa32_vfp_dreg(CPUARMState*, unsigned int)
    uint64_t* aa32_vfp_qreg(CPUARMState*, unsigned int)
    uint64_t* aa64_vfp_qreg(CPUARMState*, unsigned int)
    extern uint64_t pred_esz_masks[5]


