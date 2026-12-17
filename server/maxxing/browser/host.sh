#!/bin/sh
# The Harness Browser, inside its systemd unit (user maxxing-browser, no network of its own: PrivateNetwork).
# Two bridges, then Chromium:
#  - 127.0.0.1:3128 (this unit's own loopback) -> the proxy of Harness Maxxing (a unix socket of the run folder);
#  - the run folder's cdp.sock (0600) -> Chromium's DevTools port (this unit's own loopback, unreachable outside).
# Paths are the unit's mount points; MX_* override them (tests run it without a unit).
# Inside the unit, HOME is always the unit's private /tmp, whatever the launcher passed (a wrapper's --setenv wins
# over the unit's Environment=): Chromium's crash handler needs a writable HOME, or Chromium stops at once.
[ -z "$MX_RUN" ] && export HOME=/tmp XDG_CONFIG_HOME=/tmp/.config XDG_CACHE_HOME=/tmp/.cache
R="${MX_RUN:-/mxrun}"
P="${MX_PROXY_PORT:-3128}"
D="${MX_CDP_PORT:-9222}"
socat "TCP-LISTEN:$P,bind=127.0.0.1,reuseaddr,fork" "UNIX-CONNECT:$R/proxy.sock" &
socat "UNIX-LISTEN:$R/cdp.sock,mode=600,unlink-early,fork" "TCP:127.0.0.1:$D" &
# The noVNC display (MX_VNC=1, once the screen is installed: browser.display()): a virtual screen (Xvfb), Chromium with a real window
# on it, and x11vnc on the run folder's vnc.sock (reached only by Harness Maxxing, which relays it to noVNC). All in
# this unit: same memory cap and sandbox as Chromium. No window manager: every window takes the whole screen.
if [ -n "$MX_VNC" ]; then
  N="${MX_DISPLAY:-99}"
  # Only who holds the run folder's cookie (0600) reaches the screen: without a unit (rootless install) its socket
  # /tmp/.X11-unix/X<N> is shared with every account of the server, which would otherwise see and drive the browser.
  # No xauth: an empty cookie file, the screen stays closed (vnc_available() reports xauth as missing).
  export XAUTHORITY="$R/Xauthority"
  rm -f "$XAUTHORITY"
  (umask 077; : > "$XAUTHORITY"
   xauth -q -f "$XAUTHORITY" add ":$N" . "$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')") >/dev/null 2>&1
  Xvfb ":$N" -screen 0 "${MX_SCREEN:-1440x900}x24" -nolisten tcp -auth "$XAUTHORITY" -noreset >/dev/null 2>&1 &
  i=0
  while [ ! -S "/tmp/.X11-unix/X$N" ] && [ "$i" -lt 100 ]; do sleep 0.1; i=$((i + 1)); done
  export DISPLAY=":$N" GOOGLE_API_KEY=no GOOGLE_DEFAULT_CLIENT_ID=no GOOGLE_DEFAULT_CLIENT_SECRET=no
  # One x11vnc per tile of the screen (MX_TILES tiles of MX_TILE, side by side; one tile = the whole screen when
  # unset): vnc.sock shows the first, vnc1.sock the second... Several navigators are watched at once, each in its
  # tile, and an x11vnc nobody is connected to costs next to nothing.
  T="${MX_TILES:-1}"
  TW="${MX_TILE%x*}"; TH="${MX_TILE#*x}"
  t=0
  while [ "$t" -lt "$T" ]; do
    if [ "$t" -eq 0 ]; then S="$R/vnc.sock"; else S="$R/vnc$t.sock"; fi
    if [ "$T" -gt 1 ]; then CLIP="-clip ${TW}x${TH}+$((TW * t))+0"; else CLIP=""; fi
    rm -f "$S"
    (while :; do
       # shellcheck disable=SC2086
       x11vnc -display ":$N" -unixsock "$S" -rfbport 0 -forever -shared -nopw -norc -quiet -noxrecord \
         -repeat -nolookup -cursor arrow $CLIP >/dev/null 2>&1
       rm -f "$S"; sleep 1
     done) &
    t=$((t + 1))
  done
fi
exec "${MX_CHROME:-/opt/mxchrome/chrome}" --remote-debugging-port="$D" --remote-debugging-address=127.0.0.1 \
  --proxy-server="127.0.0.1:$P" --proxy-bypass-list='<-loopback>' "$@"
