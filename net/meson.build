system_ss.add(files(
  'announce.c',
  'checksum.c',
  'dgram.c',
  'dump.c',
  'eth.c',
  'filter-buffer.c',
  'filter-mirror.c',
  'filter.c',
  'hub.c',
  'net.c',
  'queue.c',
  'socket.c',
  'stream.c',
  'stream_data.c',
  'util.c',
))
if have_hmp
  system_ss.add(files('net-hmp-cmds.c'))
endif

if get_option('replication').allowed() or \
    get_option('colo_proxy').allowed()
  system_ss.add(files('colo-compare.c'))
  system_ss.add(files('colo.c'))
else
  system_ss.add(files('colo-stubs.c'))
endif

if get_option('colo_proxy').allowed()
  system_ss.add(files('filter-rewriter.c'))
endif

system_ss.add(when: 'CONFIG_TCG', if_true: files('filter-replay.c'))

if have_l2tpv3
  system_ss.add(files('l2tpv3.c'))
endif
if enable_passt
  system_ss.add(files('passt.c'))
endif
system_ss.add(when: slirp, if_true: files('slirp.c'))
system_ss.add(when: vde, if_true: files('vde.c'))
if have_netmap
  system_ss.add(files('netmap.c'))
endif

system_ss.add(when: [libxdp, libbpf], if_true: files('af-xdp.c'))

# The x-pyqemu-link netdev (fork, D51/D56; default off).  Its D6 wire
# codec is generated at build time from pyqemu/link/link.proto by an
# in-tree script (D52): no protoc and no protobuf runtime in the C
# build.  The generated files are build outputs, never checked in.
pyqemu_link_codec = []
if get_option('pyqemu_link')
  pyqemu_link_codec = custom_target('pyqemu-link-proto',
    input: meson.project_source_root() / 'pyqemu' / 'link' / 'link.proto',
    output: ['pyqemu-link-proto.h', 'pyqemu-link-proto.c'],
    depend_files: files('../scripts/pyqemu-link-codegen.py'),
    command: [python, files('../scripts/pyqemu-link-codegen.py'),
              '@INPUT@', '@OUTPUT0@', '@OUTPUT1@'])
  system_ss.add(files('pyqemu-link.c', 'pyqemu-link-pb.c'),
                pyqemu_link_codec)
endif

if have_vhost_net_user
  system_ss.add(when: 'CONFIG_VIRTIO_NET', if_true: files('vhost-user.c'))
endif
stub_ss.add(files('vhost-user-stub.c'))

if host_os == 'windows'
  system_ss.add(files('tap-win32.c'))
elif host_os == 'linux'
  system_ss.add(files('tap.c', 'tap-linux.c'))
elif host_os in bsd_oses
  system_ss.add(files('tap.c', 'tap-bsd.c'))
elif host_os == 'sunos'
  system_ss.add(files('tap.c', 'tap-solaris.c'))
else
  system_ss.add(files('tap.c', 'tap-stub.c'))
endif
if have_vhost_net_vdpa
  system_ss.add(when: 'CONFIG_VIRTIO_NET', if_true: files('vhost-vdpa.c'))
endif
stub_ss.add(files('vhost-vdpa-stub.c'))

vmnet_files = files(
  'vmnet-common.m',
  'vmnet-bridged.m',
  'vmnet-host.c',
  'vmnet-shared.c'
)
system_ss.add(when: vmnet, if_true: vmnet_files)
subdir('can')
