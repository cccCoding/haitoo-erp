#!/bin/bash
# 安装时由 configure-certbot.sh 固化项目、证书来源及挂载目录。
set -euo pipefail
project=$1
source_dir=$2
target=$3
shift 3
domain=${1:?}
[[ ${RENEWED_LINEAGE:?} == "$source_dir" ]] || exit 0
cd "$project"
umask 077

nginx() {
    sudo ./deploy/tencent.sh exec -T edge nginx "$@"
}

# 只处理约定的普通文件，避免覆盖其他证书管理器的符号链接。
for file in fullchain.pem private.key; do
    [[ -f "$target/$file" && ! -L "$target/$file" ]] || exit 1
done
work=$(mktemp -d "$target/.renew.XXXXXXXX")
changed=0
cleanup() {
    status=$?
    if (( changed )); then
        echo '部署证书失败，恢复旧证书' >&2
        mv -f "$work/old.key" "$target/private.key" &&
        mv -f "$work/old.pem" "$target/fullchain.pem" &&
        nginx -t && nginx -s reload || {
            echo "回退失败，请检查 $work 和 edge 日志" >&2
            exit 1
        }
    fi
    rm -rf -- "$work"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

install -m 600 "$source_dir/privkey.pem" "$work/new.key"
install -m 644 "$source_dir/fullchain.pem" "$work/new.pem"
openssl x509 -in "$work/new.pem" -noout -checkend 0
openssl x509 -in "$work/new.pem" -noout -pubkey > "$work/cert.pub"
openssl pkey -in "$work/new.key" -pubout > "$work/key.pub"
cmp "$work/cert.pub" "$work/key.pub"
for host in "$@"; do
    openssl verify -verify_hostname "$host" -untrusted "$work/new.pem" "$work/new.pem"
done

cp -p "$target/private.key" "$work/old.key"
cp -p "$target/fullchain.pem" "$work/old.pem"
changed=1
mv -f "$work/new.key" "$target/private.key"
mv -f "$work/new.pem" "$target/fullchain.pem"
nginx -t
nginx -s reload

# reload 只发送信号，等待新 worker 实际送出目标证书。
expected=$(openssl x509 -in "$target/fullchain.pem" -noout -fingerprint -sha256)
for attempt in {1..10}; do
    if timeout 3 openssl s_client -connect 127.0.0.1:443 -servername "$domain" \
            </dev/null > "$work/served" 2>/dev/null &&
            actual=$(openssl x509 -in "$work/served" -noout -fingerprint -sha256 2>/dev/null) &&
            [[ "$actual" == "$expected" ]]; then
        changed=0
        echo "$domain 已加载目标证书"
        exit 0
    fi
    sleep 1
done
exit 1
