#!/bin/bash
# 已有 Certbot SAN 证书和运行中的腾讯云 edge。参数为证书名称及证书挂载目录。
set -euo pipefail
cd "$(dirname "$0")/.."
name=${1:?请提供 Certbot 证书名称}
target=${2:-/opt/haitoo/certs}
[[ $EUID == 0 && "$name" =~ ^[a-zA-Z0-9.-]+$ && "$target" == /* ]] || exit 2
source_dir=/etc/letsencrypt/live/$name
hooks=/etc/letsencrypt/renewal-hooks/deploy
hook=$hooks/haitoo-edge
root=/var/lib/haitoo/acme
domains=()
for key in ERP_DOMAIN ADMIN_DOMAIN API_DOMAIN; do
    domain=$(sudo ./deploy/tencent.sh exec -T edge printenv "$key")
    [[ -n "$domain" ]]
    domains+=("$domain")
done
[[ -r "$source_dir/privkey.pem" ]]
sudo ./deploy/tencent.sh exec -T edge cat /etc/nginx/certs/fullchain.pem | cmp - "$target/fullchain.pem"
install -d -m 755 "$hooks" "$root/.well-known/acme-challenge"
temp=$(mktemp -d)
trap 'rm -rf -- "$temp"' EXIT
# 将代码复制到 root 管理的目录，避免续期时依赖工作区中的钩子版本。
{
    echo '#!/bin/bash'
    printf 'set --'
    printf ' %q' "$PWD" "$source_dir" "$target" "${domains[@]}"
    printf '\n'
    tail -n +2 deploy/certbot-deploy.sh
} > "$temp/hook"
bash -n "$temp/hook"
certbot reconfigure --non-interactive --cert-name "$name" --webroot --webroot-path "$root"
install -m 700 "$temp/hook" "$hook"
RENEWED_LINEAGE="$source_dir" "$hook"
systemctl enable --now certbot.timer
