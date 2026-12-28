can_ss = ss.source_set()
can_ss.add(files('can_core.c', 'can_host.c'))
if host_os == 'linux'
  can_ss.add(files('can_socketcan.c'))
endif
# can-host-pyqemu-link (fork, D77 O2 stage B): needs the generated D6
# codec of the x-pyqemu-link netdev, so the same default-off option.
if get_option('pyqemu_link')
  can_ss.add(files('can_pyqemu_link.c', 'can_pyqemu_link_frame.c'),
             pyqemu_link_codec)
endif

system_ss.add_all(when: 'CONFIG_CAN_BUS', if_true: can_ss)
