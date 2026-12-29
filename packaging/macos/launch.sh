#!/bin/sh
set -eu
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
here=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
cd "$here"
id=$(cat runtime.sha256)
base="$HOME/Library/Application Support/org.ghrah.desktop.arm64/$id"
export XDG_DATA_HOME="$base/data"
root="$base/runtime"
mkdir -p "$base"
action=${1:-open}
case "$action" in open|-psn_*) exec 2>> "$base/launch.log" ;; esac
case "$action" in
    --stop|--status) exec "$root/bin/python" -IB "$root/runtime.py" "${action#--}" ;;
    --verify|open|-psn_*) ;;
    *) exit 64 ;;
esac
temp=
finish() {
    result=$?
    if [ -n "$temp" ]; then /bin/rm -rf "$temp"; fi
    if [ "$result" -ne 0 ] && [ "$action" != --verify ]; then
        detail=$(tail -n 1 "$base/launch.log")
        case "$detail" in
            "Observer 端口 "*|"实例启动失败"*|"等待连接时安装代已改变") ;;
            *) detail="请检查启动日志" ;;
        esac
        /usr/bin/osascript -e 'on run argv' -e 'display alert "ghrah 启动失败" message (item 1 of argv) as critical' -e 'end run' "$detail  $base/launch.log" || true
    fi
    exit "$result"
}
trap finish EXIT
if [ ! -d "$root" ]; then
    [ "$(openssl dgst -sha256 -binary runtime.tar.gz | od -An -tx1 | tr -d "[:space:]")" = "$id" ]
    temp=$(mktemp -d "$base/.unpack.XXXXXXXX")
    tar -xzf runtime.tar.gz -C "$temp"
    "$temp/bin/python" -IB -c 'import os,sys; os.rename(sys.argv[1],sys.argv[2])' "$temp" "$root"
    temp=
fi
cd "$root"
if [ ! -f .installed ]; then
    bin/python -IB runtime.py install >/dev/null
    touch .installed
fi
if [ "$action" = --verify ]; then
    bin/python -IB runtime.py open >/dev/null
    bin/ghrah distro status desktop --json
    exit 0
fi
bin/python -IB runtime.py open >/dev/null
exec "$here/../MacOS/ghrah-observer-tauri" --instance desktop --ghrah "$root/bin/ghrah"
