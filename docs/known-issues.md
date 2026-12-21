# Known issues

The output of build.py dist has not been loaded on a device.

## Skipped modules

Twenty vendor entries have no source in the Samsung release:

    fpsgo_cus, fpsgo_int, sched_cus, met_drv_secure_v3, task_turbo_cus,
    hbt_driver, mtk_input/fingerprint/goodix/{4.14,5.10},
    vendor/mediatek/tests/ktf/kernel, vendor/mediatek/tests/kernel/ktf_testcase,
    mtk_input/{FT3518U,GT9886,GT9916,NT36672C,ST61Y,synaptics_tcm},
    cpufreq_cus, cpufreq_int, afs_core_cus, afs_core_int

## Partial modules

hbt_driver/{Kbuild,Makefile} are dangling symlinks to ../../hbt_driver, which
is not in the Samsung release. hbt.ko builds; the symlinked sub-module does
not. The module reports partial with exit 3.

## Open decisions

ISP variants: mtk_imgsys_isp8.ko links against mtk_imgsys_cmdq_isp8 and
mtk_hcp_isp8; mtk_imgsys_isp71.ko, mtk_imgsys_isp7s.ko and
mtk_imgsys_isp7sp.ko link against the legacy mtk_imgsys_cmdq and mtk_hcp.
Both families ship in dist/. Which one mt6877 loads is unresolved.

mtk_ccu variants: mtk_ccu.ko and mtk_ccu_mssv.ko from the device modules and
mtk_ccuv.ko from vendor export the same three symbols with CRC 0x2fdb450c.
All three ship. Which one a platform loads is unresolved.

gen4m_s1 variants: five wlan_drv_gen4m_* names exist in several source
directories and ship under their source directory names: 6768/, 6833/, 6877/,
6991_6653/, 6991_6653_dx5_2g2a_tc10sp/, gen4m/, gen4m_s1/. One variant per
name can load.

## Conflicting CRCs

Fifteen symbols are exported by more than one module with different CRCs and
have no undefined consumer: connsys_dedicated_log_path_apsoc_init,
connsys_dedicated_log_path_apsoc_deinit, gt9896s_register_ext_module,
gt9896s_unregister_ext_module, gt9896s_ts_irq_enable,
lpm_dbg_plat_ops_register, mtk_ccu_get_pdev, mtk_ccu_da_to_va,
mtk_hcp_get_mem_info, mtk_imgsys_main_power_ctrl, mtk_imgsys_probe,
mtk_imgsys_remove, mtk_imgsys_runtime_resume, mtk_imgsys_runtime_suspend,
mtk_imgsys_shutdown.

gConEmiSize is dropped from the gen4m_s1 variant of wlan_drv_gen4m_6877; the
shipped wmt_drv copy has CRC 0xF6499C27.

## Unresolved symbols

Nine modules from samsung_device_modules import 28 symbols whose providers
are not in the Samsung release:

    blk-sec-wb.ko          ufs_sec_is_wb_supported, ufs_sec_wb_ctrl,
                           ufs_sec_wb_register_reset_notify
    goodix_ts_berlin.ko    manager_notifier_register, stui_i2c_lock,
                           stui_i2c_unlock, vbus_notifier_register
    leds-mt6360.ko         flashlight_dev_register_by_device_id,
                           flashlight_dev_unregister_by_device_id,
                           flashlight_kicker_pbm, flashlight_pt_is_low,
                           imgsensor_sysfs_get_camera_class
    sec_common_fn.ko       manager_notifier_register,
                           manager_notifier_unregister, vbus_notifier_register,
                           vbus_notifier_unregister
    sec_reboot.ko          sec_abc_get_enabled
    sec_reset.ko           mtk_pmic_homekey_status, mtk_pmic_pwrkey_status
    smcdsd_panel.ko        register_dev_ril_bridge_event_notifier
    snd-soc-tfa98xx.ko     mtk_spk_recv_ipi_buf_from_dsp,
                           mtk_spk_send_ipi_buf_to_dsp, mtk_spk_set_type
    usb_f_ss_mon_gadget.ko get_otg_notify, send_otg_notify,
                           send_usb_err_uevent, set_usb_enumeration_state,
                           store_usblog_notify
