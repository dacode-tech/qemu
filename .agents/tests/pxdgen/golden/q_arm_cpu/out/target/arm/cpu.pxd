from libc.stdint cimport uint32_t as uint32_t
from libc.stdint cimport uint64_t as uint64_t
from libc.stdint cimport uint8_t as uint8_t
from libc.stdint cimport int32_t as int32_t
from libc.stddef cimport size_t as size_t

cdef extern from "target/arm/cpu.h":
    const int R_SVCR_SM_SHIFT
    const int R_SVCR_SM_LENGTH
    const int R_SVCR_SM_MASK
    const int R_SVCR_ZA_SHIFT
    const int R_SVCR_ZA_LENGTH
    const int R_SVCR_ZA_MASK
    const int R_SMCR_LEN_SHIFT
    const int R_SMCR_LEN_LENGTH
    const int R_SMCR_LEN_MASK
    const int R_SMCR_EZT0_SHIFT
    const int R_SMCR_EZT0_LENGTH
    const int R_SMCR_EZT0_MASK
    const int R_SMCR_FA64_SHIFT
    const int R_SMCR_FA64_LENGTH
    const unsigned int R_SMCR_FA64_MASK
    const int R_V7M_CCR_NONBASETHRDENA_SHIFT
    const int R_V7M_CCR_NONBASETHRDENA_LENGTH
    const int R_V7M_CCR_NONBASETHRDENA_MASK
    const int R_V7M_CCR_USERSETMPEND_SHIFT
    const int R_V7M_CCR_USERSETMPEND_LENGTH
    const int R_V7M_CCR_USERSETMPEND_MASK
    const int R_V7M_CCR_UNALIGN_TRP_SHIFT
    const int R_V7M_CCR_UNALIGN_TRP_LENGTH
    const int R_V7M_CCR_UNALIGN_TRP_MASK
    const int R_V7M_CCR_DIV_0_TRP_SHIFT
    const int R_V7M_CCR_DIV_0_TRP_LENGTH
    const int R_V7M_CCR_DIV_0_TRP_MASK
    const int R_V7M_CCR_BFHFNMIGN_SHIFT
    const int R_V7M_CCR_BFHFNMIGN_LENGTH
    const int R_V7M_CCR_BFHFNMIGN_MASK
    const int R_V7M_CCR_STKALIGN_SHIFT
    const int R_V7M_CCR_STKALIGN_LENGTH
    const int R_V7M_CCR_STKALIGN_MASK
    const int R_V7M_CCR_STKOFHFNMIGN_SHIFT
    const int R_V7M_CCR_STKOFHFNMIGN_LENGTH
    const int R_V7M_CCR_STKOFHFNMIGN_MASK
    const int R_V7M_CCR_DC_SHIFT
    const int R_V7M_CCR_DC_LENGTH
    const int R_V7M_CCR_DC_MASK
    const int R_V7M_CCR_IC_SHIFT
    const int R_V7M_CCR_IC_LENGTH
    const int R_V7M_CCR_IC_MASK
    const int R_V7M_CCR_BP_SHIFT
    const int R_V7M_CCR_BP_LENGTH
    const int R_V7M_CCR_BP_MASK
    const int R_V7M_CCR_LOB_SHIFT
    const int R_V7M_CCR_LOB_LENGTH
    const int R_V7M_CCR_LOB_MASK
    const int R_V7M_CCR_TRD_SHIFT
    const int R_V7M_CCR_TRD_LENGTH
    const int R_V7M_CCR_TRD_MASK
    const int R_V7M_SCR_SLEEPONEXIT_SHIFT
    const int R_V7M_SCR_SLEEPONEXIT_LENGTH
    const int R_V7M_SCR_SLEEPONEXIT_MASK
    const int R_V7M_SCR_SLEEPDEEP_SHIFT
    const int R_V7M_SCR_SLEEPDEEP_LENGTH
    const int R_V7M_SCR_SLEEPDEEP_MASK
    const int R_V7M_SCR_SLEEPDEEPS_SHIFT
    const int R_V7M_SCR_SLEEPDEEPS_LENGTH
    const int R_V7M_SCR_SLEEPDEEPS_MASK
    const int R_V7M_SCR_SEVONPEND_SHIFT
    const int R_V7M_SCR_SEVONPEND_LENGTH
    const int R_V7M_SCR_SEVONPEND_MASK
    const int R_V7M_AIRCR_VECTRESET_SHIFT
    const int R_V7M_AIRCR_VECTRESET_LENGTH
    const int R_V7M_AIRCR_VECTRESET_MASK
    const int R_V7M_AIRCR_VECTCLRACTIVE_SHIFT
    const int R_V7M_AIRCR_VECTCLRACTIVE_LENGTH
    const int R_V7M_AIRCR_VECTCLRACTIVE_MASK
    const int R_V7M_AIRCR_SYSRESETREQ_SHIFT
    const int R_V7M_AIRCR_SYSRESETREQ_LENGTH
    const int R_V7M_AIRCR_SYSRESETREQ_MASK
    const int R_V7M_AIRCR_SYSRESETREQS_SHIFT
    const int R_V7M_AIRCR_SYSRESETREQS_LENGTH
    const int R_V7M_AIRCR_SYSRESETREQS_MASK
    const int R_V7M_AIRCR_PRIGROUP_SHIFT
    const int R_V7M_AIRCR_PRIGROUP_LENGTH
    const int R_V7M_AIRCR_PRIGROUP_MASK
    const int R_V7M_AIRCR_BFHFNMINS_SHIFT
    const int R_V7M_AIRCR_BFHFNMINS_LENGTH
    const int R_V7M_AIRCR_BFHFNMINS_MASK
    const int R_V7M_AIRCR_PRIS_SHIFT
    const int R_V7M_AIRCR_PRIS_LENGTH
    const int R_V7M_AIRCR_PRIS_MASK
    const int R_V7M_AIRCR_ENDIANNESS_SHIFT
    const int R_V7M_AIRCR_ENDIANNESS_LENGTH
    const int R_V7M_AIRCR_ENDIANNESS_MASK
    const int R_V7M_AIRCR_VECTKEY_SHIFT
    const int R_V7M_AIRCR_VECTKEY_LENGTH
    const unsigned int R_V7M_AIRCR_VECTKEY_MASK
    const int R_V7M_CFSR_IACCVIOL_SHIFT
    const int R_V7M_CFSR_IACCVIOL_LENGTH
    const int R_V7M_CFSR_IACCVIOL_MASK
    const int R_V7M_CFSR_DACCVIOL_SHIFT
    const int R_V7M_CFSR_DACCVIOL_LENGTH
    const int R_V7M_CFSR_DACCVIOL_MASK
    const int R_V7M_CFSR_MUNSTKERR_SHIFT
    const int R_V7M_CFSR_MUNSTKERR_LENGTH
    const int R_V7M_CFSR_MUNSTKERR_MASK
    const int R_V7M_CFSR_MSTKERR_SHIFT
    const int R_V7M_CFSR_MSTKERR_LENGTH
    const int R_V7M_CFSR_MSTKERR_MASK
    const int R_V7M_CFSR_MLSPERR_SHIFT
    const int R_V7M_CFSR_MLSPERR_LENGTH
    const int R_V7M_CFSR_MLSPERR_MASK
    const int R_V7M_CFSR_MMARVALID_SHIFT
    const int R_V7M_CFSR_MMARVALID_LENGTH
    const int R_V7M_CFSR_MMARVALID_MASK
    const int R_V7M_CFSR_IBUSERR_SHIFT
    const int R_V7M_CFSR_IBUSERR_LENGTH
    const int R_V7M_CFSR_IBUSERR_MASK
    const int R_V7M_CFSR_PRECISERR_SHIFT
    const int R_V7M_CFSR_PRECISERR_LENGTH
    const int R_V7M_CFSR_PRECISERR_MASK
    const int R_V7M_CFSR_IMPRECISERR_SHIFT
    const int R_V7M_CFSR_IMPRECISERR_LENGTH
    const int R_V7M_CFSR_IMPRECISERR_MASK
    const int R_V7M_CFSR_UNSTKERR_SHIFT
    const int R_V7M_CFSR_UNSTKERR_LENGTH
    const int R_V7M_CFSR_UNSTKERR_MASK
    const int R_V7M_CFSR_STKERR_SHIFT
    const int R_V7M_CFSR_STKERR_LENGTH
    const int R_V7M_CFSR_STKERR_MASK
    const int R_V7M_CFSR_LSPERR_SHIFT
    const int R_V7M_CFSR_LSPERR_LENGTH
    const int R_V7M_CFSR_LSPERR_MASK
    const int R_V7M_CFSR_BFARVALID_SHIFT
    const int R_V7M_CFSR_BFARVALID_LENGTH
    const int R_V7M_CFSR_BFARVALID_MASK
    const int R_V7M_CFSR_UNDEFINSTR_SHIFT
    const int R_V7M_CFSR_UNDEFINSTR_LENGTH
    const int R_V7M_CFSR_UNDEFINSTR_MASK
    const int R_V7M_CFSR_INVSTATE_SHIFT
    const int R_V7M_CFSR_INVSTATE_LENGTH
    const int R_V7M_CFSR_INVSTATE_MASK
    const int R_V7M_CFSR_INVPC_SHIFT
    const int R_V7M_CFSR_INVPC_LENGTH
    const int R_V7M_CFSR_INVPC_MASK
    const int R_V7M_CFSR_NOCP_SHIFT
    const int R_V7M_CFSR_NOCP_LENGTH
    const int R_V7M_CFSR_NOCP_MASK
    const int R_V7M_CFSR_STKOF_SHIFT
    const int R_V7M_CFSR_STKOF_LENGTH
    const int R_V7M_CFSR_STKOF_MASK
    const int R_V7M_CFSR_UNALIGNED_SHIFT
    const int R_V7M_CFSR_UNALIGNED_LENGTH
    const int R_V7M_CFSR_UNALIGNED_MASK
    const int R_V7M_CFSR_DIVBYZERO_SHIFT
    const int R_V7M_CFSR_DIVBYZERO_LENGTH
    const int R_V7M_CFSR_DIVBYZERO_MASK
    const int R_V7M_CFSR_MMFSR_SHIFT
    const int R_V7M_CFSR_MMFSR_LENGTH
    const int R_V7M_CFSR_MMFSR_MASK
    const int R_V7M_CFSR_BFSR_SHIFT
    const int R_V7M_CFSR_BFSR_LENGTH
    const int R_V7M_CFSR_BFSR_MASK
    const int R_V7M_CFSR_UFSR_SHIFT
    const int R_V7M_CFSR_UFSR_LENGTH
    const unsigned int R_V7M_CFSR_UFSR_MASK
    const int R_V7M_HFSR_VECTTBL_SHIFT
    const int R_V7M_HFSR_VECTTBL_LENGTH
    const int R_V7M_HFSR_VECTTBL_MASK
    const int R_V7M_HFSR_FORCED_SHIFT
    const int R_V7M_HFSR_FORCED_LENGTH
    const int R_V7M_HFSR_FORCED_MASK
    const int R_V7M_HFSR_DEBUGEVT_SHIFT
    const int R_V7M_HFSR_DEBUGEVT_LENGTH
    const unsigned int R_V7M_HFSR_DEBUGEVT_MASK
    const int R_V7M_DFSR_HALTED_SHIFT
    const int R_V7M_DFSR_HALTED_LENGTH
    const int R_V7M_DFSR_HALTED_MASK
    const int R_V7M_DFSR_BKPT_SHIFT
    const int R_V7M_DFSR_BKPT_LENGTH
    const int R_V7M_DFSR_BKPT_MASK
    const int R_V7M_DFSR_DWTTRAP_SHIFT
    const int R_V7M_DFSR_DWTTRAP_LENGTH
    const int R_V7M_DFSR_DWTTRAP_MASK
    const int R_V7M_DFSR_VCATCH_SHIFT
    const int R_V7M_DFSR_VCATCH_LENGTH
    const int R_V7M_DFSR_VCATCH_MASK
    const int R_V7M_DFSR_EXTERNAL_SHIFT
    const int R_V7M_DFSR_EXTERNAL_LENGTH
    const int R_V7M_DFSR_EXTERNAL_MASK
    const int R_V7M_SFSR_INVEP_SHIFT
    const int R_V7M_SFSR_INVEP_LENGTH
    const int R_V7M_SFSR_INVEP_MASK
    const int R_V7M_SFSR_INVIS_SHIFT
    const int R_V7M_SFSR_INVIS_LENGTH
    const int R_V7M_SFSR_INVIS_MASK
    const int R_V7M_SFSR_INVER_SHIFT
    const int R_V7M_SFSR_INVER_LENGTH
    const int R_V7M_SFSR_INVER_MASK
    const int R_V7M_SFSR_AUVIOL_SHIFT
    const int R_V7M_SFSR_AUVIOL_LENGTH
    const int R_V7M_SFSR_AUVIOL_MASK
    const int R_V7M_SFSR_INVTRAN_SHIFT
    const int R_V7M_SFSR_INVTRAN_LENGTH
    const int R_V7M_SFSR_INVTRAN_MASK
    const int R_V7M_SFSR_LSPERR_SHIFT
    const int R_V7M_SFSR_LSPERR_LENGTH
    const int R_V7M_SFSR_LSPERR_MASK
    const int R_V7M_SFSR_SFARVALID_SHIFT
    const int R_V7M_SFSR_SFARVALID_LENGTH
    const int R_V7M_SFSR_SFARVALID_MASK
    const int R_V7M_SFSR_LSERR_SHIFT
    const int R_V7M_SFSR_LSERR_LENGTH
    const int R_V7M_SFSR_LSERR_MASK
    const int R_V7M_MPU_CTRL_ENABLE_SHIFT
    const int R_V7M_MPU_CTRL_ENABLE_LENGTH
    const int R_V7M_MPU_CTRL_ENABLE_MASK
    const int R_V7M_MPU_CTRL_HFNMIENA_SHIFT
    const int R_V7M_MPU_CTRL_HFNMIENA_LENGTH
    const int R_V7M_MPU_CTRL_HFNMIENA_MASK
    const int R_V7M_MPU_CTRL_PRIVDEFENA_SHIFT
    const int R_V7M_MPU_CTRL_PRIVDEFENA_LENGTH
    const int R_V7M_MPU_CTRL_PRIVDEFENA_MASK
    const int R_V7M_CLIDR_CTYPE_ALL_SHIFT
    const int R_V7M_CLIDR_CTYPE_ALL_LENGTH
    const int R_V7M_CLIDR_CTYPE_ALL_MASK
    const int R_V7M_CLIDR_LOUIS_SHIFT
    const int R_V7M_CLIDR_LOUIS_LENGTH
    const int R_V7M_CLIDR_LOUIS_MASK
    const int R_V7M_CLIDR_LOC_SHIFT
    const int R_V7M_CLIDR_LOC_LENGTH
    const int R_V7M_CLIDR_LOC_MASK
    const int R_V7M_CLIDR_LOUU_SHIFT
    const int R_V7M_CLIDR_LOUU_LENGTH
    const int R_V7M_CLIDR_LOUU_MASK
    const int R_V7M_CLIDR_ICB_SHIFT
    const int R_V7M_CLIDR_ICB_LENGTH
    const unsigned int R_V7M_CLIDR_ICB_MASK
    const int R_V7M_CSSELR_IND_SHIFT
    const int R_V7M_CSSELR_IND_LENGTH
    const int R_V7M_CSSELR_IND_MASK
    const int R_V7M_CSSELR_LEVEL_SHIFT
    const int R_V7M_CSSELR_LEVEL_LENGTH
    const int R_V7M_CSSELR_LEVEL_MASK
    const int R_V7M_CSSELR_INDEX_SHIFT
    const int R_V7M_CSSELR_INDEX_LENGTH
    const int R_V7M_CSSELR_INDEX_MASK
    const int R_V7M_FPCCR_LSPACT_SHIFT
    const int R_V7M_FPCCR_LSPACT_LENGTH
    const int R_V7M_FPCCR_LSPACT_MASK
    const int R_V7M_FPCCR_USER_SHIFT
    const int R_V7M_FPCCR_USER_LENGTH
    const int R_V7M_FPCCR_USER_MASK
    const int R_V7M_FPCCR_S_SHIFT
    const int R_V7M_FPCCR_S_LENGTH
    const int R_V7M_FPCCR_S_MASK
    const int R_V7M_FPCCR_THREAD_SHIFT
    const int R_V7M_FPCCR_THREAD_LENGTH
    const int R_V7M_FPCCR_THREAD_MASK
    const int R_V7M_FPCCR_HFRDY_SHIFT
    const int R_V7M_FPCCR_HFRDY_LENGTH
    const int R_V7M_FPCCR_HFRDY_MASK
    const int R_V7M_FPCCR_MMRDY_SHIFT
    const int R_V7M_FPCCR_MMRDY_LENGTH
    const int R_V7M_FPCCR_MMRDY_MASK
    const int R_V7M_FPCCR_BFRDY_SHIFT
    const int R_V7M_FPCCR_BFRDY_LENGTH
    const int R_V7M_FPCCR_BFRDY_MASK
    const int R_V7M_FPCCR_SFRDY_SHIFT
    const int R_V7M_FPCCR_SFRDY_LENGTH
    const int R_V7M_FPCCR_SFRDY_MASK
    const int R_V7M_FPCCR_MONRDY_SHIFT
    const int R_V7M_FPCCR_MONRDY_LENGTH
    const int R_V7M_FPCCR_MONRDY_MASK
    const int R_V7M_FPCCR_SPLIMVIOL_SHIFT
    const int R_V7M_FPCCR_SPLIMVIOL_LENGTH
    const int R_V7M_FPCCR_SPLIMVIOL_MASK
    const int R_V7M_FPCCR_UFRDY_SHIFT
    const int R_V7M_FPCCR_UFRDY_LENGTH
    const int R_V7M_FPCCR_UFRDY_MASK
    const int R_V7M_FPCCR_RES0_SHIFT
    const int R_V7M_FPCCR_RES0_LENGTH
    const int R_V7M_FPCCR_RES0_MASK
    const int R_V7M_FPCCR_TS_SHIFT
    const int R_V7M_FPCCR_TS_LENGTH
    const int R_V7M_FPCCR_TS_MASK
    const int R_V7M_FPCCR_CLRONRETS_SHIFT
    const int R_V7M_FPCCR_CLRONRETS_LENGTH
    const int R_V7M_FPCCR_CLRONRETS_MASK
    const int R_V7M_FPCCR_CLRONRET_SHIFT
    const int R_V7M_FPCCR_CLRONRET_LENGTH
    const int R_V7M_FPCCR_CLRONRET_MASK
    const int R_V7M_FPCCR_LSPENS_SHIFT
    const int R_V7M_FPCCR_LSPENS_LENGTH
    const int R_V7M_FPCCR_LSPENS_MASK
    const int R_V7M_FPCCR_LSPEN_SHIFT
    const int R_V7M_FPCCR_LSPEN_LENGTH
    const int R_V7M_FPCCR_LSPEN_MASK
    const int R_V7M_FPCCR_ASPEN_SHIFT
    const int R_V7M_FPCCR_ASPEN_LENGTH
    const unsigned int R_V7M_FPCCR_ASPEN_MASK
    const int R_V7M_VPR_P0_SHIFT
    const int R_V7M_VPR_P0_LENGTH
    const int R_V7M_VPR_P0_MASK
    const int R_V7M_VPR_MASK01_SHIFT
    const int R_V7M_VPR_MASK01_LENGTH
    const int R_V7M_VPR_MASK01_MASK
    const int R_V7M_VPR_MASK23_SHIFT
    const int R_V7M_VPR_MASK23_LENGTH
    const int R_V7M_VPR_MASK23_MASK
    const int R_GPCCR_PPS_SHIFT
    const int R_GPCCR_PPS_LENGTH
    const int R_GPCCR_PPS_MASK
    const int R_GPCCR_RLPAD_SHIFT
    const int R_GPCCR_RLPAD_LENGTH
    const int R_GPCCR_RLPAD_MASK
    const int R_GPCCR_NSPAD_SHIFT
    const int R_GPCCR_NSPAD_LENGTH
    const int R_GPCCR_NSPAD_MASK
    const int R_GPCCR_SPAD_SHIFT
    const int R_GPCCR_SPAD_LENGTH
    const int R_GPCCR_SPAD_MASK
    const int R_GPCCR_IRGN_SHIFT
    const int R_GPCCR_IRGN_LENGTH
    const int R_GPCCR_IRGN_MASK
    const int R_GPCCR_ORGN_SHIFT
    const int R_GPCCR_ORGN_LENGTH
    const int R_GPCCR_ORGN_MASK
    const int R_GPCCR_SH_SHIFT
    const int R_GPCCR_SH_LENGTH
    const int R_GPCCR_SH_MASK
    const int R_GPCCR_PGS_SHIFT
    const int R_GPCCR_PGS_LENGTH
    const int R_GPCCR_PGS_MASK
    const int R_GPCCR_GPC_SHIFT
    const int R_GPCCR_GPC_LENGTH
    const int R_GPCCR_GPC_MASK
    const int R_GPCCR_GPCP_SHIFT
    const int R_GPCCR_GPCP_LENGTH
    const int R_GPCCR_GPCP_MASK
    const int R_GPCCR_TBGPCD_SHIFT
    const int R_GPCCR_TBGPCD_LENGTH
    const int R_GPCCR_TBGPCD_MASK
    const int R_GPCCR_NSO_SHIFT
    const int R_GPCCR_NSO_LENGTH
    const int R_GPCCR_NSO_MASK
    const int R_GPCCR_L0GPTSZ_SHIFT
    const int R_GPCCR_L0GPTSZ_LENGTH
    const int R_GPCCR_L0GPTSZ_MASK
    const int R_GPCCR_APPSAA_SHIFT
    const int R_GPCCR_APPSAA_LENGTH
    const int R_GPCCR_APPSAA_MASK
    const int R_GPCCR_SA_SHIFT
    const int R_GPCCR_SA_LENGTH
    const int R_GPCCR_SA_MASK
    const int R_GPCCR_NSP_SHIFT
    const int R_GPCCR_NSP_LENGTH
    const int R_GPCCR_NSP_MASK
    const int R_GPCCR_NA6_SHIFT
    const int R_GPCCR_NA6_LENGTH
    const int R_GPCCR_NA6_MASK
    const int R_GPCCR_NA7_SHIFT
    const int R_GPCCR_NA7_LENGTH
    const int R_GPCCR_NA7_MASK
    const int R_GPCCR_GPCBW_SHIFT
    const int R_GPCCR_GPCBW_LENGTH
    const int R_GPCCR_GPCBW_MASK
    const int R_GPCBW_BWSIZE_SHIFT
    const int R_GPCBW_BWSIZE_LENGTH
    const unsigned long R_GPCBW_BWSIZE_MASK
    const int R_GPCBW_BWSTRIDE_SHIFT
    const int R_GPCBW_BWSTRIDE_LENGTH
    const unsigned long R_GPCBW_BWSTRIDE_MASK
    const int R_GPCBW_BWADDR_SHIFT
    const int R_GPCBW_BWADDR_LENGTH
    const int R_GPCBW_BWADDR_MASK
    const int R_MFAR_FPA_SHIFT
    const int R_MFAR_FPA_LENGTH
    const unsigned long R_MFAR_FPA_MASK
    const int R_MFAR_NSE_SHIFT
    const int R_MFAR_NSE_LENGTH
    const unsigned long R_MFAR_NSE_MASK
    const int R_MFAR_NS_SHIFT
    const int R_MFAR_NS_LENGTH
    const unsigned long R_MFAR_NS_MASK
    const int R_TBFLAG_ANY_AARCH64_STATE_SHIFT
    const int R_TBFLAG_ANY_AARCH64_STATE_LENGTH
    const int R_TBFLAG_ANY_AARCH64_STATE_MASK
    const int R_TBFLAG_ANY_SS_ACTIVE_SHIFT
    const int R_TBFLAG_ANY_SS_ACTIVE_LENGTH
    const int R_TBFLAG_ANY_SS_ACTIVE_MASK
    const int R_TBFLAG_ANY_PSTATE__SS_SHIFT
    const int R_TBFLAG_ANY_PSTATE__SS_LENGTH
    const int R_TBFLAG_ANY_PSTATE__SS_MASK
    const int R_TBFLAG_ANY_BE_DATA_SHIFT
    const int R_TBFLAG_ANY_BE_DATA_LENGTH
    const int R_TBFLAG_ANY_BE_DATA_MASK
    const int R_TBFLAG_ANY_MMUIDX_SHIFT
    const int R_TBFLAG_ANY_MMUIDX_LENGTH
    const int R_TBFLAG_ANY_MMUIDX_MASK
    const int R_TBFLAG_ANY_FPEXC_EL_SHIFT
    const int R_TBFLAG_ANY_FPEXC_EL_LENGTH
    const int R_TBFLAG_ANY_FPEXC_EL_MASK
    const int R_TBFLAG_ANY_ALIGN_MEM_SHIFT
    const int R_TBFLAG_ANY_ALIGN_MEM_LENGTH
    const int R_TBFLAG_ANY_ALIGN_MEM_MASK
    const int R_TBFLAG_ANY_PSTATE__IL_SHIFT
    const int R_TBFLAG_ANY_PSTATE__IL_LENGTH
    const int R_TBFLAG_ANY_PSTATE__IL_MASK
    const int R_TBFLAG_ANY_FGT_ACTIVE_SHIFT
    const int R_TBFLAG_ANY_FGT_ACTIVE_LENGTH
    const int R_TBFLAG_ANY_FGT_ACTIVE_MASK
    const int R_TBFLAG_ANY_FGT_SVC_SHIFT
    const int R_TBFLAG_ANY_FGT_SVC_LENGTH
    const int R_TBFLAG_ANY_FGT_SVC_MASK
    const int R_TBFLAG_ANY_PSTATE__UINJ_SHIFT
    const int R_TBFLAG_ANY_PSTATE__UINJ_LENGTH
    const int R_TBFLAG_ANY_PSTATE__UINJ_MASK
    const int R_TBFLAG_AM32_CONDEXEC_SHIFT
    const int R_TBFLAG_AM32_CONDEXEC_LENGTH
    const unsigned int R_TBFLAG_AM32_CONDEXEC_MASK
    const int R_TBFLAG_AM32_THUMB_SHIFT
    const int R_TBFLAG_AM32_THUMB_LENGTH
    const int R_TBFLAG_AM32_THUMB_MASK
    const int R_TBFLAG_A32_VECLEN_SHIFT
    const int R_TBFLAG_A32_VECLEN_LENGTH
    const int R_TBFLAG_A32_VECLEN_MASK
    const int R_TBFLAG_A32_VECSTRIDE_SHIFT
    const int R_TBFLAG_A32_VECSTRIDE_LENGTH
    const int R_TBFLAG_A32_VECSTRIDE_MASK
    const int R_TBFLAG_A32_VFPEN_SHIFT
    const int R_TBFLAG_A32_VFPEN_LENGTH
    const int R_TBFLAG_A32_VFPEN_MASK
    const int R_TBFLAG_A32_SCTLR__B_SHIFT
    const int R_TBFLAG_A32_SCTLR__B_LENGTH
    const int R_TBFLAG_A32_SCTLR__B_MASK
    const int R_TBFLAG_A32_HSTR_ACTIVE_SHIFT
    const int R_TBFLAG_A32_HSTR_ACTIVE_LENGTH
    const int R_TBFLAG_A32_HSTR_ACTIVE_MASK
    const int R_TBFLAG_A32_NS_SHIFT
    const int R_TBFLAG_A32_NS_LENGTH
    const int R_TBFLAG_A32_NS_MASK
    const int R_TBFLAG_A32_SME_TRAP_NONSTREAMING_SHIFT
    const int R_TBFLAG_A32_SME_TRAP_NONSTREAMING_LENGTH
    const int R_TBFLAG_A32_SME_TRAP_NONSTREAMING_MASK
    const int R_TBFLAG_A32_NEONEXC_EL_SHIFT
    const int R_TBFLAG_A32_NEONEXC_EL_LENGTH
    const int R_TBFLAG_A32_NEONEXC_EL_MASK
    const int R_TBFLAG_A32_D32DIS_SHIFT
    const int R_TBFLAG_A32_D32DIS_LENGTH
    const int R_TBFLAG_A32_D32DIS_MASK
    const int R_TBFLAG_M32_HANDLER_SHIFT
    const int R_TBFLAG_M32_HANDLER_LENGTH
    const int R_TBFLAG_M32_HANDLER_MASK
    const int R_TBFLAG_M32_STACKCHECK_SHIFT
    const int R_TBFLAG_M32_STACKCHECK_LENGTH
    const int R_TBFLAG_M32_STACKCHECK_MASK
    const int R_TBFLAG_M32_LSPACT_SHIFT
    const int R_TBFLAG_M32_LSPACT_LENGTH
    const int R_TBFLAG_M32_LSPACT_MASK
    const int R_TBFLAG_M32_NEW_FP_CTXT_NEEDED_SHIFT
    const int R_TBFLAG_M32_NEW_FP_CTXT_NEEDED_LENGTH
    const int R_TBFLAG_M32_NEW_FP_CTXT_NEEDED_MASK
    const int R_TBFLAG_M32_FPCCR_S_WRONG_SHIFT
    const int R_TBFLAG_M32_FPCCR_S_WRONG_LENGTH
    const int R_TBFLAG_M32_FPCCR_S_WRONG_MASK
    const int R_TBFLAG_M32_MVE_NO_PRED_SHIFT
    const int R_TBFLAG_M32_MVE_NO_PRED_LENGTH
    const int R_TBFLAG_M32_MVE_NO_PRED_MASK
    const int R_TBFLAG_M32_SECURE_SHIFT
    const int R_TBFLAG_M32_SECURE_LENGTH
    const int R_TBFLAG_M32_SECURE_MASK
    const int R_TBFLAG_A64_TBII_SHIFT
    const int R_TBFLAG_A64_TBII_LENGTH
    const int R_TBFLAG_A64_TBII_MASK
    const int R_TBFLAG_A64_SVEEXC_EL_SHIFT
    const int R_TBFLAG_A64_SVEEXC_EL_LENGTH
    const int R_TBFLAG_A64_SVEEXC_EL_MASK
    const int R_TBFLAG_A64_VL_SHIFT
    const int R_TBFLAG_A64_VL_LENGTH
    const int R_TBFLAG_A64_VL_MASK
    const int R_TBFLAG_A64_PAUTH_ACTIVE_SHIFT
    const int R_TBFLAG_A64_PAUTH_ACTIVE_LENGTH
    const int R_TBFLAG_A64_PAUTH_ACTIVE_MASK
    const int R_TBFLAG_A64_BT_SHIFT
    const int R_TBFLAG_A64_BT_LENGTH
    const int R_TBFLAG_A64_BT_MASK
    const int R_TBFLAG_A64_BTYPE_SHIFT
    const int R_TBFLAG_A64_BTYPE_LENGTH
    const int R_TBFLAG_A64_BTYPE_MASK
    const int R_TBFLAG_A64_TBID_SHIFT
    const int R_TBFLAG_A64_TBID_LENGTH
    const int R_TBFLAG_A64_TBID_MASK
    const int R_TBFLAG_A64_UNPRIV_SHIFT
    const int R_TBFLAG_A64_UNPRIV_LENGTH
    const int R_TBFLAG_A64_UNPRIV_MASK
    const int R_TBFLAG_A64_ATA_SHIFT
    const int R_TBFLAG_A64_ATA_LENGTH
    const int R_TBFLAG_A64_ATA_MASK
    const int R_TBFLAG_A64_TCMA_SHIFT
    const int R_TBFLAG_A64_TCMA_LENGTH
    const int R_TBFLAG_A64_TCMA_MASK
    const int R_TBFLAG_A64_MTE_ACTIVE_SHIFT
    const int R_TBFLAG_A64_MTE_ACTIVE_LENGTH
    const int R_TBFLAG_A64_MTE_ACTIVE_MASK
    const int R_TBFLAG_A64_MTE0_ACTIVE_SHIFT
    const int R_TBFLAG_A64_MTE0_ACTIVE_LENGTH
    const int R_TBFLAG_A64_MTE0_ACTIVE_MASK
    const int R_TBFLAG_A64_SMEEXC_EL_SHIFT
    const int R_TBFLAG_A64_SMEEXC_EL_LENGTH
    const int R_TBFLAG_A64_SMEEXC_EL_MASK
    const int R_TBFLAG_A64_PSTATE_SM_SHIFT
    const int R_TBFLAG_A64_PSTATE_SM_LENGTH
    const int R_TBFLAG_A64_PSTATE_SM_MASK
    const int R_TBFLAG_A64_PSTATE_ZA_SHIFT
    const int R_TBFLAG_A64_PSTATE_ZA_LENGTH
    const int R_TBFLAG_A64_PSTATE_ZA_MASK
    const int R_TBFLAG_A64_SVL_SHIFT
    const int R_TBFLAG_A64_SVL_LENGTH
    const int R_TBFLAG_A64_SVL_MASK
    const int R_TBFLAG_A64_SME_TRAP_NONSTREAMING_SHIFT
    const int R_TBFLAG_A64_SME_TRAP_NONSTREAMING_LENGTH
    const int R_TBFLAG_A64_SME_TRAP_NONSTREAMING_MASK
    const int R_TBFLAG_A64_TRAP_ERET_SHIFT
    const int R_TBFLAG_A64_TRAP_ERET_LENGTH
    const int R_TBFLAG_A64_TRAP_ERET_MASK
    const int R_TBFLAG_A64_NAA_SHIFT
    const int R_TBFLAG_A64_NAA_LENGTH
    const int R_TBFLAG_A64_NAA_MASK
    const int R_TBFLAG_A64_ATA0_SHIFT
    const int R_TBFLAG_A64_ATA0_LENGTH
    const unsigned int R_TBFLAG_A64_ATA0_MASK
    const int R_TBFLAG_A64_NV_SHIFT
    const int R_TBFLAG_A64_NV_LENGTH
    const unsigned long R_TBFLAG_A64_NV_MASK
    const int R_TBFLAG_A64_NV1_SHIFT
    const int R_TBFLAG_A64_NV1_LENGTH
    const unsigned long R_TBFLAG_A64_NV1_MASK
    const int R_TBFLAG_A64_NV2_SHIFT
    const int R_TBFLAG_A64_NV2_LENGTH
    const unsigned long R_TBFLAG_A64_NV2_MASK
    const int R_TBFLAG_A64_E2H_SHIFT
    const int R_TBFLAG_A64_E2H_LENGTH
    const unsigned long R_TBFLAG_A64_E2H_MASK
    const int R_TBFLAG_A64_NV2_MEM_BE_SHIFT
    const int R_TBFLAG_A64_NV2_MEM_BE_LENGTH
    const unsigned long R_TBFLAG_A64_NV2_MEM_BE_MASK
    const int R_TBFLAG_A64_AH_SHIFT
    const int R_TBFLAG_A64_AH_LENGTH
    const unsigned long R_TBFLAG_A64_AH_MASK
    const int R_TBFLAG_A64_NEP_SHIFT
    const int R_TBFLAG_A64_NEP_LENGTH
    const unsigned long R_TBFLAG_A64_NEP_MASK
    const int R_TBFLAG_A64_ZT0EXC_EL_SHIFT
    const int R_TBFLAG_A64_ZT0EXC_EL_LENGTH
    const unsigned long R_TBFLAG_A64_ZT0EXC_EL_MASK
    const int R_TBFLAG_A64_GCS_EN_SHIFT
    const int R_TBFLAG_A64_GCS_EN_LENGTH
    const unsigned long R_TBFLAG_A64_GCS_EN_MASK
    const int R_TBFLAG_A64_GCS_RVCEN_SHIFT
    const int R_TBFLAG_A64_GCS_RVCEN_LENGTH
    const unsigned long R_TBFLAG_A64_GCS_RVCEN_MASK
    const int R_TBFLAG_A64_GCSSTR_EL_SHIFT
    const int R_TBFLAG_A64_GCSSTR_EL_LENGTH
    const unsigned long R_TBFLAG_A64_GCSSTR_EL_MASK
    const int R_TBFLAG_A64_FPMR_EL_SHIFT
    const int R_TBFLAG_A64_FPMR_EL_LENGTH
    const unsigned long R_TBFLAG_A64_FPMR_EL_MASK
    const int R_TBFLAG_A64_MTE_STORE_ONLY_SHIFT
    const int R_TBFLAG_A64_MTE_STORE_ONLY_LENGTH
    const unsigned long R_TBFLAG_A64_MTE_STORE_ONLY_MASK
    const int R_TBFLAG_A64_MTE0_STORE_ONLY_SHIFT
    const int R_TBFLAG_A64_MTE0_STORE_ONLY_LENGTH
    const unsigned long R_TBFLAG_A64_MTE0_STORE_ONLY_MASK
    const int R_TBFLAG_A64_MTX_SHIFT
    const int R_TBFLAG_A64_MTX_LENGTH
    const unsigned long R_TBFLAG_A64_MTX_MASK
    const int QEMU_PSCI_CONDUIT_DISABLED
    const int QEMU_PSCI_CONDUIT_SMC
    const int QEMU_PSCI_CONDUIT_HVC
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
    struct arm_boot_info:
        pass
    ctypedef ArchCPU ARMCPU
    ctypedef struct CPUState:
        pass
    # ctypedef CPUState CPUState
    struct _GHashTable:
        pass
    ctypedef _GHashTable GHashTable
    ctypedef struct QEMUTimer:
        pass
    # ctypedef QEMUTimer QEMUTimer
    struct IRQState:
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
    struct ARMCPRegMigTolerance:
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
    struct _GByteArray:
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
    ctypedef struct pxdgen_anon_pxdgen_anon_DynamicGDBFeatureInfo_0_0 "__typeof__(((DynamicGDBFeatureInfo *)0)->data.cpregs)":
        uint32_t* keys
    ctypedef union pxdgen_anon_DynamicGDBFeatureInfo_0 "__typeof__(((DynamicGDBFeatureInfo *)0)->data)":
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
    ctypedef enum ARMHaltReason:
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
        uint64_t _unused_csselr0
        uint64_t csselr_ns
        uint64_t _unused_csselr1
        uint64_t csselr_s
        uint64_t csselr_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_1_0:
        uint64_t _unused_sctlr
        uint64_t sctlr_ns
        uint64_t hsctlr
        uint64_t sctlr_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_1:
        uint64_t _unused_sctlr
        uint64_t sctlr_ns
        uint64_t hsctlr
        uint64_t sctlr_s
        uint64_t sctlr_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_2_0:
        uint64_t _unused_ttbr0_0
        uint64_t ttbr0_ns
        uint64_t _unused_ttbr0_1
        uint64_t ttbr0_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_2:
        uint64_t _unused_ttbr0_0
        uint64_t ttbr0_ns
        uint64_t _unused_ttbr0_1
        uint64_t ttbr0_s
        uint64_t ttbr0_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_3_0:
        uint64_t _unused_ttbr1_0
        uint64_t ttbr1_ns
        uint64_t _unused_ttbr1_1
        uint64_t ttbr1_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_3:
        uint64_t _unused_ttbr1_0
        uint64_t ttbr1_ns
        uint64_t _unused_ttbr1_1
        uint64_t ttbr1_s
        uint64_t ttbr1_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_4_0:
        uint64_t dacr_ns
        uint64_t dacr_s
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_4_1:
        uint64_t dacr32_el2
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_4:
        uint64_t dacr_ns
        uint64_t dacr_s
        uint64_t dacr32_el2
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_5_0:
        uint64_t ifsr_ns
        uint64_t ifsr_s
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_5_1:
        uint64_t ifsr32_el2
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_5:
        uint64_t ifsr_ns
        uint64_t ifsr_s
        uint64_t ifsr32_el2
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_6_0:
        uint64_t _unused_dfsr
        uint64_t dfsr_ns
        uint64_t hsr
        uint64_t dfsr_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_6:
        uint64_t _unused_dfsr
        uint64_t dfsr_ns
        uint64_t hsr
        uint64_t dfsr_s
        uint64_t esr_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_7_0:
        uint64_t _unused_far0
        uint32_t dfar_ns
        uint32_t ifar_ns
        uint32_t dfar_s
        uint32_t ifar_s
        uint64_t _unused_far3
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_7:
        uint64_t _unused_far0
        uint32_t dfar_ns
        uint32_t ifar_ns
        uint32_t dfar_s
        uint32_t ifar_s
        uint64_t _unused_far3
        uint64_t far_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_8_0:
        uint64_t _unused_par_0
        uint64_t par_ns
        uint64_t _unused_par_1
        uint64_t par_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_8:
        uint64_t _unused_par_0
        uint64_t par_ns
        uint64_t _unused_par_1
        uint64_t par_s
        uint64_t par_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_9_0:
        uint64_t _unused_mair_0
        uint32_t mair0_ns
        uint32_t mair1_ns
        uint64_t _unused_mair_1
        uint32_t mair0_s
        uint32_t mair1_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_9:
        uint64_t _unused_mair_0
        uint32_t mair0_ns
        uint32_t mair1_ns
        uint64_t _unused_mair_1
        uint32_t mair0_s
        uint32_t mair1_s
        uint64_t mair_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_10_0:
        uint64_t _unused_vbar
        uint64_t vbar_ns
        uint64_t hvbar
        uint64_t vbar_s
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_10:
        uint64_t _unused_vbar
        uint64_t vbar_ns
        uint64_t hvbar
        uint64_t vbar_s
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
        uint64_t _unused_contextidr_0
        uint64_t contextidr_ns
        uint64_t _unused_contextidr_1
        uint64_t contextidr_s
        uint64_t contextidr_el[4]
    ctypedef struct pxdgen_anon_pxdgen_anon_pxdgen_anon_CPUArchState_0_13_0:
        uint64_t tpidrurw_ns
        uint64_t tpidrprw_ns
        uint64_t htpidr
        uint64_t _tpidr_el3
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_13:
        uint64_t tpidrurw_ns
        uint64_t tpidrprw_ns
        uint64_t htpidr
        uint64_t _tpidr_el3
        uint64_t tpidr_el[4]
    cdef union pxdgen_anon_pxdgen_anon_CPUArchState_0_14:
        uint64_t tpidruro_ns
        uint64_t tpidrro_el[1]
    ctypedef struct pxdgen_anon_CPUArchState_0 "__typeof__(((CPUArchState *)0)->cp15)":
        uint32_t c0_cpuid
        uint64_t _unused_csselr0
        uint64_t csselr_ns
        uint64_t _unused_csselr1
        uint64_t csselr_s
        uint64_t csselr_el[4]
        uint64_t _unused_sctlr
        uint64_t sctlr_ns
        uint64_t hsctlr
        uint64_t sctlr_s
        uint64_t sctlr_el[4]
        uint64_t sctlr2_el[4]
        uint64_t vsctlr
        uint64_t cpacr_el1
        uint64_t cptr_el[4]
        uint64_t sder
        uint32_t nsacr
        uint64_t _unused_ttbr0_0
        uint64_t ttbr0_ns
        uint64_t _unused_ttbr0_1
        uint64_t ttbr0_s
        uint64_t ttbr0_el[4]
        uint64_t _unused_ttbr1_0
        uint64_t ttbr1_ns
        uint64_t _unused_ttbr1_1
        uint64_t ttbr1_s
        uint64_t ttbr1_el[4]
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
        uint64_t dacr_ns
        uint64_t dacr_s
        uint64_t dacr32_el2
        uint32_t pmsav5_data_ap
        uint32_t pmsav5_insn_ap
        uint64_t hcr_el2
        uint64_t hcrx_el2
        uint64_t scr_el3
        uint64_t ifsr_ns
        uint64_t ifsr_s
        uint64_t ifsr32_el2
        uint64_t _unused_dfsr
        uint64_t dfsr_ns
        uint64_t hsr
        uint64_t dfsr_s
        uint64_t esr_el[4]
        uint32_t c6_region[8]
        uint64_t _unused_far0
        uint32_t dfar_ns
        uint32_t ifar_ns
        uint32_t dfar_s
        uint32_t ifar_s
        uint64_t _unused_far3
        uint64_t far_el[4]
        uint64_t hpfar_el2
        uint64_t hstr_el2
        uint64_t _unused_par_0
        uint64_t par_ns
        uint64_t _unused_par_1
        uint64_t par_s
        uint64_t par_el[4]
        uint32_t c9_insn
        uint32_t c9_data
        uint64_t c9_pmcr
        uint64_t c9_pmcnten
        uint64_t c9_pmovsr
        uint64_t c9_pmuserenr
        uint64_t c9_pmselr
        uint64_t c9_pminten
        uint64_t _unused_mair_0
        uint32_t mair0_ns
        uint32_t mair1_ns
        uint64_t _unused_mair_1
        uint32_t mair0_s
        uint32_t mair1_s
        uint64_t mair_el[4]
        uint64_t mair2_el[4]
        uint64_t _unused_vbar
        uint64_t vbar_ns
        uint64_t hvbar
        uint64_t vbar_s
        uint64_t vbar_el[4]
        uint32_t mvbar
        uint64_t rvbar
        uint32_t fcseidr_ns
        uint32_t fcseidr_s
        uint64_t _unused_contextidr_0
        uint64_t contextidr_ns
        uint64_t _unused_contextidr_1
        uint64_t contextidr_s
        uint64_t contextidr_el[4]
        uint64_t tpidrurw_ns
        uint64_t tpidrprw_ns
        uint64_t htpidr
        uint64_t _tpidr_el3
        uint64_t tpidr_el[4]
        uint64_t tpidr2_el0
        uint64_t tpidrurw_s
        uint64_t tpidrprw_s
        uint64_t tpidruro_s
        uint64_t tpidruro_ns
        uint64_t tpidrro_el[1]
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
    ctypedef struct pxdgen_anon_CPUArchState_1 "__typeof__(((CPUArchState *)0)->gicv5_cpuif)":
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
    ctypedef struct pxdgen_anon_CPUArchState_2 "__typeof__(((CPUArchState *)0)->v7m)":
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
    ctypedef struct pxdgen_anon_CPUArchState_3 "__typeof__(((CPUArchState *)0)->exception)":
        uint64_t syndrome
        uint64_t vaddress
        uint32_t fsr
        uint32_t target_el
    ctypedef struct pxdgen_anon_CPUArchState_4 "__typeof__(((CPUArchState *)0)->serror)":
        uint8_t pending
        uint8_t has_esr
        uint64_t esr
    ctypedef struct pxdgen_anon_CPUArchState_5 "__typeof__(((CPUArchState *)0)->vfp)":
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
    ctypedef struct pxdgen_anon_CPUArchState_6 "__typeof__(((CPUArchState *)0)->keys)":
        ARMPACKey apia
        ARMPACKey apib
        ARMPACKey apda
        ARMPACKey apdb
        ARMPACKey apga
    ctypedef struct pxdgen_anon_CPUArchState_7 "__typeof__(((CPUArchState *)0)->za_state)":
        uint64_t zt0[8]
        ARMVectorReg za[256]
    ctypedef struct pxdgen_anon_CPUArchState_8 "__typeof__(((CPUArchState *)0)->end_reset_fields)":
        pass
    ctypedef struct pxdgen_anon_CPUArchState_9 "__typeof__(((CPUArchState *)0)->pmsav7)":
        uint32_t* drbar
        uint32_t* drsr
        uint32_t* dracr
        uint32_t rnr[2]
    ctypedef struct pxdgen_anon_CPUArchState_10 "__typeof__(((CPUArchState *)0)->pmsav8)":
        uint32_t* rbar[2]
        uint32_t* rlar[2]
        uint32_t* hprbar
        uint32_t* hprlar
        uint32_t mair0[2]
        uint32_t mair1[2]
        uint32_t hprselr
    ctypedef struct pxdgen_anon_CPUArchState_11 "__typeof__(((CPUArchState *)0)->sau)":
        uint32_t* rbar
        uint32_t* rlar
        uint32_t rnr
        uint32_t ctrl
    ctypedef struct pxdgen_anon_CPUArchState_12 "__typeof__(((CPUArchState *)0)->gicv5)":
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
        const arm_boot_info* boot_info
        void* gicv3state
        pxdgen_anon_CPUArchState_12 gicv5
    ctypedef CPUArchState CPUARMState
    void set_feature(CPUARMState*, int)
    void unset_feature(CPUARMState*, int)
    ctypedef void ARMELChangeHookFn(ARMCPU*, void*)
    # ctypedef ARMELChangeHook ARMELChangeHook
    ctypedef struct pxdgen_anon_ARMELChangeHook_0 "__typeof__(((ARMELChangeHook *)0)->node)":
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
    ctypedef struct ARMISARegisters:
        uint32_t mvfr0
        uint32_t mvfr1
        uint32_t mvfr2
        uint32_t dbgdidr
        uint32_t dbgdevid
        uint32_t dbgdevid1
        uint64_t reset_pmcr_el0
        uint64_t idregs[63]
    ctypedef struct pxdgen_anon_ArchCPU_0 "__typeof__(((ArchCPU *)0)->pre_el_change_hooks)":
        ARMELChangeHook* lh_first
    ctypedef struct pxdgen_anon_ArchCPU_1 "__typeof__(((ArchCPU *)0)->el_change_hooks)":
        ARMELChangeHook* lh_first
    ctypedef struct pxdgen_anon_ArchCPU_2 "__typeof__(((ArchCPU *)0)->cpreg_mig_tolerances)":
        ARMCPRegMigTolerance* lh_first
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
        ARMISARegisters isar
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
        const ARMCPUInfo* info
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
    extern const VMStateDescription vmstate_arm_cpu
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
    bint is_a64(const CPUARMState*)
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
    int arm_feature(const CPUARMState*, int)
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
    bint arm_sctlr_b(const CPUARMState*)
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
    extern const uint64_t pred_esz_masks[5]


