#!/system/bin/sh
# Explicit recovery only: do not install as a boot service.
# Requires root and a confirmed CNSS EADDRINUSE restart loop.
set -eu
p=/data/vendor/wifi/sockets/cnss_user_server
state=$(getprop init.svc.cnss-daemon)
[ "$state" = restarting ] || { echo "CNSS is not restarting; no change."; exit 1; }
dmesg | grep -F "cnss-daemon: Fail to bind user socket Address already in use" | tail -1 | grep -q . || {
    echo "No matching bind error; no change."; exit 1;
}
[ -S "$p" ] || { echo "No stale socket candidate."; exit 1; }
[ -r /proc/1/net/unix ] && [ -r /proc/net/unix ] || { echo "Socket tables unavailable."; exit 1; }
setprop ctl.stop cnss-daemon
# Always attempt to restart on an early exit.
trap 'setprop ctl.start cnss-daemon' EXIT
sleep 2
[ "$(getprop init.svc.cnss-daemon)" = stopped ] || { echo "Service not stopped."; exit 1; }
if grep -Fq "$p" /proc/net/unix || grep -Fq "$p" /proc/1/net/unix; then
    echo "Active socket found; no file changed."; exit 1
fi
[ -S "$p" ] || { echo "Socket disappeared; no file changed."; exit 1; }
backup="$p.stale.$(date +%s).$$"
[ ! -e "$backup" ] || exit 1
mv "$p" "$backup"
echo "Stale socket preserved: $backup"
setprop ctl.start cnss-daemon
trap - EXIT
sleep 12
getprop init.svc.cnss-daemon
if [ "$(getprop init.svc.cnss-daemon)" = running ] && grep -Fq "$p" /proc/1/net/unix; then
    echo "CNSS recovery PASS"
else
    echo "CNSS not verified; backup retained, inspect logs."; exit 1
fi
