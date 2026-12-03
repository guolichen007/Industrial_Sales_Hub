#!/usr/bin/env bash
# ISH-CLOUD 服务器环境初始化（root，幂等：每步先检查、不覆盖已有配置/数据）。
# 只做“环境”层：Docker/Compose、Swap、实例目录/环境文件/数据库初始化脚本、TLS、Nginx 站点与来源白名单、
# certbot 续期 deploy-hook、systemd 定时与告警。应用发行版部署用 ish-cloud-ctl deploy（本脚本不构建/不启动应用）。
# 用法：sudo bash infra/cloud/ish-cloud-setup.sh <实例名> --release-dir <发行版目录> [--domain <域名>]
#        [--subnet <实例内部网段，默认 172.28.0.0/24>] [--acme-webroot <目录>] [--allow <IPv4[,IPv4...]> | --public]
#   --public：该实例对公网开放（移除来源 IP 白名单；精确域名 + 未知 Host 拒绝 + 必须登录保持不变；OWNER 批准后使用）
# R02-P5：
#   - 实例名转换为合法数据库标识符（连字符 → 下划线），数据库/角色名与 compose 卷/镜像名分别使用各自合法形式；
#   - 不再无条件 restart docker：daemon.json 已存在则不改；新建 daemon.json 时如已有运行中的容器则拒绝重启并提示人工窗口；
#   - 生成 Nginx 来源白名单 ish-allow.conf（不存在时；--allow 显式给出验收来源 IPv4，未给出则仅本机/内部网段 → 公网 403）；
#   - 证书：已有 Let's Encrypt lineage 时直接同步（不生成 QA 私有 CA）；否则仅在首次时生成内部验收证书作为占位；
#   - 安装 certbot 与续期 deploy-hook（经 ish-cloud-ctl tls-sync --reload 同步并核验 nginx 实际出示的新证书）。
set -euo pipefail

INST=${1:?实例名（如 qa、r02）}
shift
RELEASE_DIR=""; DOMAIN="www.work.bolenteck.com"; SUBNET="172.28.0.0/24"; ACME_WEBROOT=""; ALLOW=""; PUBLIC=0
while [[ $# -gt 0 ]]; do case "$1" in
  --release-dir) RELEASE_DIR="$2"; shift 2 ;;
  --domain) DOMAIN="$2"; shift 2 ;;
  --subnet) SUBNET="$2"; shift 2 ;;
  --acme-webroot) ACME_WEBROOT="$2"; shift 2 ;;
  --allow) ALLOW="$2"; shift 2 ;;
  --public) PUBLIC=1; shift ;;
  *) echo "未知参数 $1" >&2; exit 2 ;;
esac; done
[[ $PUBLIC -eq 1 && -n "$ALLOW" ]] && { echo "--public 与 --allow 互斥" >&2; exit 2; }
[[ -n "$RELEASE_DIR" && -d "$RELEASE_DIR/infra/cloud" ]] || { echo "需要 --release-dir 指向发行版目录（含 infra/cloud）" >&2; exit 2; }
[[ "$INST" =~ ^[a-z][a-z0-9-]{0,15}$ ]] || { echo "实例名须为小写字母开头的字母/数字/连字符（≤16）" >&2; exit 2; }
[[ "$DOMAIN" =~ ^[a-z0-9.-]+$ && "$DOMAIN" != *"*"* ]] || { echo "域名格式非法" >&2; exit 2; }
[[ "$SUBNET" =~ ^172\.(1[6-9]|2[0-9]|3[01])\.[0-9]{1,3}\.0/24$ ]] || { echo "子网须为 172.16-31.x.0/24" >&2; exit 2; }
if [[ -n "$ALLOW" ]]; then
  for ip in ${ALLOW//,/ }; do
    [[ "$ip" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}(/([0-9]|[12][0-9]|3[0-2]))?$ ]] || { echo "--allow 只接受 IPv4/CIDR：$ip" >&2; exit 2; }
  done
fi

SELF="$RELEASE_DIR/infra/cloud"
ROOT="/srv/ish/$INST"; ETC="/etc/ish/$INST"; ENV_FILE="$ETC/app.env"; INST_ENV="$ETC/instance.env"
# 实例名 → 合法 PostgreSQL 标识符（小写字母/数字/下划线，字母开头）
DB_IDENT="${INST//-/_}"
[[ "$DB_IDENT" =~ ^[a-z][a-z0-9_]{0,30}$ ]] || { echo "实例名无法转换为合法数据库标识符：$DB_IDENT" >&2; exit 2; }
DB_USER="ish_${DB_IDENT}_app"; DB_NAME="ish_${DB_IDENT}"
# 同域名多实例共享 certbot webroot：已有 renewal 配置时沿用其 webroot，否则使用实例目录
if [[ -z "$ACME_WEBROOT" ]]; then
  RENEW="/etc/letsencrypt/renewal/$DOMAIN.conf"
  if [[ -f "$RENEW" ]]; then
    ACME_WEBROOT=$(sed -n "s/^$DOMAIN = //p" "$RENEW" | head -1)
  fi
  ACME_WEBROOT="${ACME_WEBROOT:-$ROOT/webroot}"
fi

say() { printf '\n== %s ==\n' "$*"; }
gen() { openssl rand -hex "$1"; }
[[ $EUID -eq 0 ]] || { echo "必须以 root 运行" >&2; exit 1; }

# ---------- 1. 基础包与 Docker/Compose（幂等；已安装则复用，绝不无条件重启 docker） ----------
say "Docker / Compose / certbot"
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1 || ! command -v certbot >/dev/null || ! command -v envsubst >/dev/null; then
  apt-get update -qq
  apt-get install -y -qq --no-install-recommends curl ca-certificates gettext-base openssl poppler-utils docker.io docker-compose-v2 certbot
fi
docker --version; docker compose version; certbot --version
systemctl enable --now docker
if [[ ! -f /etc/docker/daemon.json ]]; then
  mkdir -p /etc/docker
  cat > /etc/docker/daemon.json <<'EOF'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "3" },
  "registry-mirrors": ["https://docker.m.daocloud.io", "https://dockerproxy.net"]
}
EOF
  if [[ -n "$(docker ps -q)" ]]; then
    echo "已写入 /etc/docker/daemon.json，但主机上有运行中的容器：不自动重启 docker（避免影响已有业务）。" >&2
    echo "请在维护窗口人工执行 systemctl restart docker 后再继续；容器日志限额已由 compose logging 单独配置。" >&2
  else
    systemctl restart docker
  fi
else
  echo "/etc/docker/daemon.json 已存在：保持不变、不重启 docker"
fi

# ---------- 2. Swap（2GB；已有任何 swap 则不改动） ----------
say "Swap"
if ! swapon --show | grep -q .; then
  SWAPF=/swapfile
  if [[ ! -f "$SWAPF" ]]; then
    fallocate -l 2G "$SWAPF" && chmod 600 "$SWAPF" && mkswap "$SWAPF"
    grep -qxF "$SWAPF none swap sw 0 0" /etc/fstab || echo "$SWAPF none swap sw 0 0" >> /etc/fstab
  fi
  swapon "$SWAPF"; swapon --show
else
  echo "已存在 swap，跳过（不扩不改）："; swapon --show
fi
[[ -f /etc/sysctl.d/90-ish.conf ]] || { printf 'vm.swappiness=10\n' > /etc/sysctl.d/90-ish.conf; sysctl -p /etc/sysctl.d/90-ish.conf >/dev/null; }

# ---------- 3. 实例目录、实例参数、环境文件与数据库初始化脚本（数据库/私有文件/备份三者独立持久化） ----------
say "实例目录与环境文件（实例 $INST，数据库标识 $DB_NAME / $DB_USER）"
install -d -o root -g root -m 0750 "$ROOT" "$ROOT/releases" "$ROOT/logs"
install -d -o 10001 -g 10001 -m 0700 "$ROOT/backups"          # 宿主备份目录（绑定进 api 容器 /backups）
install -d -o root -g root -m 0750 "$ETC" "$ETC/tls"
install -d -o root -g root -m 0755 "$ROOT/tls-public"
install -d -o 999 -g 999 -m 0750 "$ROOT/db-init"
install -d -o root -g root -m 0755 "$ACME_WEBROOT"

if [[ ! -f "$INST_ENV" ]]; then
  # 子网冲突检查：不得与其他 docker 网络重叠
  if docker network inspect $(docker network ls -q) --format '{{range .IPAM.Config}}{{.Subnet}} {{end}}' 2>/dev/null | tr ' ' '\n' | grep -qx "$SUBNET"; then
    if ! docker network inspect "ish-${INST}_internal" >/dev/null 2>&1; then
      echo "子网 $SUBNET 已被其他 docker 网络使用：请用 --subnet 指定其他 172.x.y.0/24" >&2; exit 1
    fi
  fi
  printf 'ISH_SUBNET=%s\nISH_ACME_WEBROOT=%s\n' "$SUBNET" "$ACME_WEBROOT" > "$INST_ENV"
  chmod 640 "$INST_ENV"
  echo "已生成 $INST_ENV（子网 $SUBNET，webroot $ACME_WEBROOT）"
else
  echo "$INST_ENV 已存在，跳过（不覆盖）"
fi

if [[ ! -f "$ENV_FILE" ]]; then
  DB_PASS="$(gen 24)"; SECRET="$(python3 -c 'import secrets;print(secrets.token_urlsafe(60))')"
  sed -e "s/<由部署脚本生成：至少 50 位随机字符>/$SECRET/" \
      -e "s/<由部署脚本生成>/$DB_PASS/" \
      -e "s/ish_<实例>_app/$DB_USER/g" -e "s/ish_<实例>/$DB_NAME/g" \
      -e "s/^DJANGO_ALLOWED_HOSTS=.*/DJANGO_ALLOWED_HOSTS=$DOMAIN/" \
      -e "s#^DJANGO_CSRF_TRUSTED_ORIGINS=.*#DJANGO_CSRF_TRUSTED_ORIGINS=https://$DOMAIN#" \
      "$SELF/env.example" > "$ENV_FILE"
  chmod 640 "$ENV_FILE"
  echo "已生成 $ENV_FILE（0640，不回显）"
else
  echo "$ENV_FILE 已存在，跳过（不覆盖）"
fi
grep -q '^DJANGO_SECRET_KEY=.\{50,\}' "$ENV_FILE" && ! grep -q '<由' "$ENV_FILE"
grep -q '^DATABASE_URL=postgres://' "$ENV_FILE"
grep -q '^PDF_FONT_PATH' "$ENV_FILE" && { echo "env 不应设置 PDF_FONT_PATH" >&2; exit 1; } || true

ADMIN_ENV="$ETC/db-admin.env"; INIT_SQL="$ROOT/db-init/01-app-role.sql"
if [[ ! -f "$ADMIN_ENV" && ! -f "$INIT_SQL" ]]; then
  ADMIN_PW="$(gen 24)"
  DB_PASS=$(grep '^DATABASE_URL=' "$ENV_FILE" | sed -E 's|.*://[^:]+:([^@]+)@.*|\1|')
  (umask 077; printf 'POSTGRES_PASSWORD=%s\n' "$ADMIN_PW" > "$ADMIN_ENV")
  cat > "$INIT_SQL" <<SQL
-- 由 ish-cloud-setup.sh 生成（仅首次初始化数据卷时执行；含口令，权限 0640 root:999）
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
CREATE ROLE "$DB_USER" LOGIN PASSWORD '$DB_PASS' NOSUPERUSER NOCREATEROLE CREATEDB;
CREATE DATABASE "$DB_NAME" OWNER "$DB_USER" ENCODING 'UTF8' TEMPLATE template0;
SQL
  chown root:999 "$INIT_SQL"; chmod 640 "$INIT_SQL"
  echo "数据库初始化配置就绪（$ADMIN_ENV / $INIT_SQL，不回显）"
elif [[ -f "$ADMIN_ENV" && -f "$INIT_SQL" ]]; then
  echo "数据库初始化配置已存在，跳过"
else
  echo "db-admin.env 与 initdb 脚本应成对存在（当前只有其一）；如需重建请删除两者后重跑（已有数据卷不受影响）" >&2
  exit 1
fi

# ---------- 4. TLS：优先同步已有 Let's Encrypt 证书；否则首次生成内部验收证书占位 ----------
say "TLS"
LIVE="/etc/letsencrypt/live/$DOMAIN"
if [[ -f "$LIVE/fullchain.pem" && -f "$LIVE/privkey.pem" ]]; then
  if [[ ! -f "$ETC/tls/fullchain.pem" ]] || ! cmp -s "$LIVE/fullchain.pem" "$ETC/tls/fullchain.pem"; then
    cat "$LIVE/fullchain.pem" > "$ETC/tls/fullchain.pem"; chmod 644 "$ETC/tls/fullchain.pem"
    (umask 077; cat "$LIVE/privkey.pem" > "$ETC/tls/privkey.pem"); chmod 600 "$ETC/tls/privkey.pem"
    echo "已同步 Let's Encrypt 证书（$LIVE）"
  else
    echo "Let's Encrypt 证书已是最新"
  fi
elif [[ ! -f "$ETC/tls/privkey.pem" ]]; then
  TMP=$(mktemp -d); cd "$TMP"
  openssl ecparam -genkey -name prime256v1 -noout -out ca-key.pem
  openssl req -x509 -new -key ca-key.pem -days 3650 -subj "/CN=ISH QA Root CA (internal acceptance only)" -out qa-ca.pem
  openssl ecparam -genkey -name prime256v1 -noout -out leaf-key.pem
  openssl req -new -key leaf-key.pem -subj "/CN=$DOMAIN" -out leaf.csr
  printf 'basicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:%s\n' "$DOMAIN" > leaf.ext
  openssl x509 -req -in leaf.csr -CA qa-ca.pem -CAkey ca-key.pem -CAcreateserial -days 397 -extfile leaf.ext -out leaf.pem
  cat leaf.pem qa-ca.pem > fullchain.pem
  install -m 600 -o root -g root ca-key.pem "$ETC/tls/ca-key.pem"
  install -m 644 -o root -g root fullchain.pem "$ETC/tls/fullchain.pem"
  install -m 600 -o root -g root leaf-key.pem "$ETC/tls/privkey.pem"
  install -m 644 -o root -g root qa-ca.pem leaf.pem "$ROOT/tls-public/"
  cd / && rm -rf "$TMP"
  echo "内部验收证书占位就绪（正式证书：ish-cloud-ctl $INST tls-issue）"
else
  echo "证书文件已存在，跳过（不覆盖）"
fi

# ---------- 5. Nginx 站点 + 来源白名单 ----------
say "Nginx 站点与来源白名单"
NGX="$ETC/nginx.conf"
ISH_INSTANCE="$INST" ISH_DOMAIN="$DOMAIN" ISH_LISTEN_ADDR="0.0.0.0" \
  envsubst '${ISH_INSTANCE} ${ISH_DOMAIN} ${ISH_LISTEN_ADDR}' < "$SELF/nginx/ish.conf.template" > "$NGX"
chmod 644 "$NGX"
grep -q "server_name $DOMAIN;" "$NGX" && grep -q "ssl_reject_handshake on;" "$NGX"
ALLOWF="$ETC/ish-allow.conf"
if [[ $PUBLIC -eq 1 ]]; then
  # 公网开放模式（OWNER 批准）：移除来源 IP 白名单——精确域名 server_name、未知 Host 444/拒绝握手、仅 HTTPS 保持不变；
  # 业务访问仍必须登录（Session + CSRF），登录限速/审计按真实客户端 IP。
  if [[ -f "$ALLOWF" ]] && grep -q '^deny all;' "$ALLOWF"; then
    cp -a "$ALLOWF" "$ALLOWF.bak-$(date +%Y%m%d%H%M%S)"
  fi
  printf '# 由 ish-cloud-setup.sh --public 生成：本实例对公网开放（无来源 IP 白名单）。\n# 精确域名与未知 Host 拒绝由 nginx.conf 保证；业务访问必须登录。恢复白名单：重新运行 setup 并给出 --allow。\n' > "$ALLOWF"
  chmod 644 "$ALLOWF"
  echo "已切换 $ALLOWF 为公网开放模式（原白名单已备份）"
elif [[ ! -f "$ALLOWF" ]] || [[ -n "$ALLOW" ]]; then
  [[ -f "$ALLOWF" ]] && cp -a "$ALLOWF" "$ALLOWF.bak-$(date +%Y%m%d%H%M%S)"
  {
    echo "# 由 ish-cloud-setup.sh 生成：QA/验收来源白名单（其余来源 403）。修改后：docker exec ish-$INST-nginx-1 nginx -s reload"
    echo "allow 127.0.0.1;"
    echo "allow $SUBNET;"
    for ip in ${ALLOW//,/ }; do echo "allow $ip;"; done
    echo "deny all;"
  } > "$ALLOWF"
  chmod 644 "$ALLOWF"
  echo "已生成 $ALLOWF（验收来源：${ALLOW:-无 → 公网全部 403}）"
  grep -q '^deny all;' "$ALLOWF" || { echo "$ALLOWF 缺少 deny all" >&2; exit 1; }
else
  echo "$ALLOWF 已存在，跳过（不覆盖）"
fi
# 任一模式都必须保留：精确域名站点 + 未知 Host 拒绝（80 返回 444、443 拒绝 TLS 握手）
grep -q "server_name $DOMAIN;" "$NGX" && grep -q "return 444;" "$NGX" && grep -q "ssl_reject_handshake on;" "$NGX" \
  || { echo "nginx.conf 缺少精确域名或未知 Host 拒绝" >&2; exit 1; }

# ---------- 6. certbot 续期 deploy-hook（同步 + 核验 nginx 实际出示新证书） ----------
say "certbot 续期 hook"
HOOK="/etc/letsencrypt/renewal-hooks/deploy/ish-tls-sync.sh"
install -d -m 0755 /etc/letsencrypt/renewal-hooks/deploy
cat > "$HOOK" <<'EOF'
#!/usr/bin/env bash
# ISH certbot deploy-hook：把续期后的证书同步给使用该域名的每个实例，并对持有公网入口的实例 reload + 核验实际出示证书
set -euo pipefail
DOM=$(basename "${RENEWED_LINEAGE:?}")
RC=0
for envf in /etc/ish/*/app.env; do
  inst=$(basename "$(dirname "$envf")")
  grep -q "^DJANGO_ALLOWED_HOSTS=$DOM\b" "$envf" || continue
  /usr/local/sbin/ish-cloud-ctl "$inst" tls-sync --reload || RC=1
done
exit $RC
EOF
chmod 700 "$HOOK"
# 旧 v5 单实例 hook 与新 hook 并存时会重复 reload：仅当新 hook 已生效才移除旧 hook
[[ -f /etc/letsencrypt/renewal-hooks/deploy/ish-qa-tls.sh ]] && echo "保留旧 hook ish-qa-tls.sh（qa 实例续期由其负责；切换到 v6 后可删除）"
systemctl enable --now certbot.timer 2>/dev/null || true

# ---------- 7. systemd 定时/告警单元与工具 ----------
say "systemd 单元"
for u in ish-backup@.service ish-backup@.timer ish-watch@.service ish-watch@.timer ish-alert@.service; do
  install -m 644 -o root -g root "$SELF/systemd/$u" /etc/systemd/system/
done
install -m 755 -o root -g root "$SELF/ish-alert" /usr/local/sbin/ish-alert
ctl_ver() { grep -oP '^# ISH_CTL_VERSION=\K[0-9]+' "$1" 2>/dev/null || echo 0; }
if [[ "$(ctl_ver "$SELF/ish-cloud-ctl")" -gt "$(ctl_ver /usr/local/sbin/ish-cloud-ctl)" ]]; then
  install -m 755 -o root -g root "$SELF/ish-cloud-ctl" /usr/local/sbin/ish-cloud-ctl
  echo "ish-cloud-ctl 已更新到 v$(ctl_ver "$SELF/ish-cloud-ctl")"
fi
systemctl daemon-reload
mkdir -p /var/lib/ish/alerts
touch /var/log/ish-alerts.log && chmod 640 /var/log/ish-alerts.log

# ---------- 8. 日志限额（journald 500MB） ----------
say "日志限额"
if [[ ! -f /etc/systemd/journald.conf.d/90-ish.conf ]]; then
  mkdir -p /etc/systemd/journald.conf.d
  printf '[Journal]\nSystemMaxUse=500M\n' > /etc/systemd/journald.conf.d/90-ish.conf
  systemctl restart systemd-journald || true
fi

say "完成"
echo "环境就绪：实例 $INST，域名 $DOMAIN，子网 $SUBNET。下一步：ish-cloud-ctl $INST deploy <发行版tar.gz> <sha256> --first"
