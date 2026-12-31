# SPDX-License-Identifier: GPL-2.0-or-later
#
# The DK2 Linux network check of the opt-in OpenSTLinux boot test (D92
# A3, qemu:U493; tests/pyqemu/test_stm32mp1_ostl_boot.py with
# PYQEMU_ETH_TEST=mock|tap).  The test types each non-comment line on
# the UART4 console after login, after an ETH_MODE=mock|tap line, and
# waits for the prompt between lines.  Rootfs tools only (busybox,
# iproute2, python3).  Each marker is printed alone on its line and is
# never typed literally (the console echo must not match it): ETH-LINK=1,
# ETH-PING-OK, ETH-UDP-OK (mock and tap), ETH-TCP-OK (tap only: TCP
# needs a host stack).  Host: 192.0.2.1 (the mock peer, or the T1 tap).
#
# systemd-networkd's 80-wired.network runs DHCP on every wired link;
# stop it so it does not reconfigure the static address
systemctl stop systemd-networkd.socket systemd-networkd 2>/dev/null; true
# the guest uptime at the start and the end (the Q10 time base record)
echo "ETH-UP0=$(cut -d' ' -f1 /proc/uptime)"
IF=end0; [ -e /sys/class/net/$IF ] || IF=eth0; echo "ETH-IF=$IF"
ip link set $IF up && ip addr flush dev $IF && ip addr add 192.0.2.2/24 dev $IF
i=0; while [ $i -lt 30 ] && \
[ "$(cat /sys/class/net/$IF/carrier 2>/dev/null)" != 1 ]; \
do sleep 1; i=$((i+1)); done
echo "ETH-LINK=$(cat /sys/class/net/$IF/carrier)"
# informational: the stmmac clock rate (U492 inferred 266.5 MHz)
echo "ETH-CLK=$(cat /sys/kernel/debug/clk/ethmac/clk_rate 2>/dev/null \
|| echo unknown)"
ping -c 3 -W 2 192.0.2.1 && echo "ETH-PING-""OK"
python3 -c "import socket as S;s=S.socket(S.AF_INET,S.SOCK_DGRAM);\
s.settimeout(5);s.sendto(b'dk2-udp',('192.0.2.1',5555));\
print('ETH-UDP-'+('OK' if s.recv(64)==b'dk2-udp' else 'BAD'))"
[ "$ETH_MODE" != tap ] || python3 -c "import socket as S;\
s=S.create_connection(('192.0.2.1',5555),10);s.sendall(b'dk2-tcp');\
print('ETH-TCP-'+('OK' if s.recv(64)==b'dk2-tcp' else 'BAD'))"
ip -s link show $IF
echo "ETH-UP1=$(cut -d' ' -f1 /proc/uptime)"
