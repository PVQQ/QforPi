#!/bin/sh
# Runs each time the service has ended. If even the program for that is broken, do the
# least that is needed: the rules of the proxy must not stay without the proxy.
cd "$(dirname "$0")/.." || exit
# A file that was cut off does nothing, and that without an error.
[ "$(/usr/bin/python3 -B -m qforpi cleanup)" = 'done' ] && exit

run=${QFORPI_RUN:-/run/qforpi}
stopped() {
    # Somebody has stopped it on purpose. It is no upgrade, and the Pi is not shutting down.
    [ -z "$(find "$run/hold" -mmin -5 2>/dev/null)" ] &&
        systemctl list-jobs --no-legend --no-pager --plain 2>/dev/null | grep -Eq '^ *[0-9]+ +qforpi\.service +stop' &&
        [ "$(systemctl show --property=SystemState --value)" != stopping ]
}
if [ -s "$run/strict" ] && ! stopped; then
    nft list set inet qforpi holding >/dev/null 2>&1 || nft -f "$run/strict"
else
    nft delete table inet qforpi
fi
# The pause between two starts
sleep 2
if stopped; then nft delete table inet qforpi 2>/dev/null; fi
exit 0
