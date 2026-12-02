#!/usr/bin/env bash
# ISH-CLOUD-R01 服务器环境初始化（root，幂等：每步先检查、不覆盖已有配置/数据）。
# 只做“环境”层：Docker/Compose、Swap、实例目录/环境文件/数据库初始化脚本、QA TLS、Nginx 站点、systemd 定时与告警。
# 应用发行版部署用 ish-cloud-ctl deploy（本脚本不构建/不启动应用）。
# 用法：sudo bash infra/cloud/ish-cloud-setup.sh <实例名> --release-dir <解压后的发行版目录> [--domain <域名>]
set -euo pipefail

INST=${1:?实例名（如 qa）}
shift
RELEASE_DIR=""
DOMAIN="www.work.bolenteck.com"
while [[ $# -gt 0 ]]; do case "$1" in
  --release-dir) RELEASE_DIR="$2"; shift 2 ;;
  --domain) DOMAIN="$2"; shift 2 ;;
  *) echo "未知参数 $1" >&2; exit 2 ;;
esac; done
[[ -n "$RELEASE_DIR" && -d "$RELEASE_DIR/infra/cloud" ]] || { echo "需要 --release-dir 指向发行版目录（含 infra/cloud）" >&2; exit 2; }
[[ "$INST" =~ ^[a-z][a-z0-9-]{0,15}$ ]] || { echo "实例名须为小写字母/数字/连字符" >&2; exit 2; }
[[ "$DOMAIN" =~ ^[a-z0-9.-]+$ && "$DOMAIN" != *"*"* ]] || { echo "域名格式非法" >&2; exit 2; }

SELF="$RELEASE_DIR/infra/cloud"
ROOT="/srv/ish/$INST"
ETC="/etc/ish/$INST"
ENV_FILE="$ETC/app.env"
CLOUD_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[[ -f "$CLOUD_DIR/ish-cloud-setup.sh" ]] || CLOUD_DIR="$SELF"

say() { printf '\n== %s ==\n' "$*"; }
gen() { openssl rand -hex "$1"; }
[[ $EUID -eq 0 ]] || { echo "必须以 root 运行" >&2; exit 1; }

# ---------- 1. 基础包与 Docker/Compose（幂等；优先复用已装版本） ----------
# C0 实测（2026-12-01）：download.docker.com 连接重置、registry-1/auth.docker.io 超时；
#   阿里云 docker-ce 镜像源缺少签名文件（Release.gpg/InRelease 404）。因此：
#   - Docker 用 Ubuntu 官方源自带的 docker.io + docker-compose-v2（经阿里云 Ubuntu 镜像，InRelease 签名链完整）；
#   - 镜像拉取经 daemon.json registry-mirrors（daoCloud 公共加速器实测匿名可达，dockerproxy.net 备用）。
say "Docker / Compose"
apt-get update -qq
apt-get install -y -qq --no-install-recommends curl ca-certificates gettext-base openssl poppler-utils
apt-get install -y -qq --no-install-recommends docker.io docker-compose-v2
docker --version; docker compose version
systemctl enable --now docker
mkdir -p /etc/docker
[[ -f /etc/docker/daemon.json ]] || cat > /etc/docker/daemon.json <<'EOF'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "3" },
  "registry-mirrors": ["https://docker.m.daocloud.io", "https://dockerproxy.net"]
}
EOF
systemctl restart docker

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
printf 'vm.swappiness=10\n' > /etc/sysctl.d/90-ish.conf
sysctl -p /etc/sysctl.d/90-ish.conf >/dev/null

# ---------- 3. 实例目录、环境文件与数据库初始化脚本 ----------
say "实例目录与环境文件"
install -d -o root -g root -m 0750 "$ROOT" "$ROOT/releases" "$ROOT/logs"
# backups 绑定进 api 容器（容器内运行用户 uid 10001），宿主目录所有权与其一致
install -d -o 10001 -g 10001 -m 0700 "$ROOT/backups"
install -d -o root -g root -m 0750 "$ETC" "$ETC/tls"
install -d -o root -g root -m 0755 "$ROOT/tls-public"
# db-init 由 postgres 容器（内部 uid 999）在首次建卷时读取
install -d -o 999 -g 999 -m 0750 "$ROOT/db-init"

DB_USER="ish_${INST}_app"
DB_NAME="ish_${INST}"
if [[ ! -f "$ENV_FILE" ]]; then
  DB_PASS="$(gen 24)"; SECRET="$(python3 -c 'import secrets;print(secrets.token_urlsafe(60))')"
  sed -e "s/<由部署脚本生成：至少 50 位随机字符>/$SECRET/" \
      -e "s/<由部署脚本生成>/$DB_PASS/" \
      -e "s/ish_<实例>_app/$DB_USER/g" -e "s/ish_<实例>/$DB_NAME/g" \
      "$SELF/env.example" > "$ENV_FILE"
  chmod 640 "$ENV_FILE"
  echo "已生成 $ENV_FILE（0640，不回显）"
else
  echo "$ENV_FILE 已存在，跳过（不覆盖）"
fi
grep -q '^DJANGO_SECRET_KEY=.\{50,\}' "$ENV_FILE" && ! grep -q '<由' "$ENV_FILE"
grep -q '^DATABASE_URL=postgres://' "$ENV_FILE"
grep -q '^PDF_FONT_PATH' "$ENV_FILE" && { echo "env 不应设置 PDF_FONT_PATH" >&2; exit 1; } || true

# 数据库超级用户口令（初始化账户）与 initdb 脚本：postgres 镜像仅首次建卷时执行 initdb 脚本；
# 与 app.env 一起生成，保证应用口令与角色一致。
ADMIN_ENV="$ETC/db-admin.env"
INIT_SQL="$ROOT/db-init/01-app-role.sql"
if [[ ! -f "$ADMIN_ENV" && ! -f "$INIT_SQL" ]]; then
  ADMIN_PW="$(gen 24)"
  DB_PASS=$(grep '^DATABASE_URL=' "$ENV_FILE" | sed -E 's|.*://[^:]+:([^@]+)@.*|\1|')
  printf 'POSTGRES_PASSWORD=%s\n' "$ADMIN_PW" > "$ADMIN_ENV"; chmod 600 "$ADMIN_ENV"
  cat > "$INIT_SQL" <<SQL
-- 由 ish-cloud-setup.sh 生成（仅首次初始化数据卷时执行；含口令，权限 0640 root:999）
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
CREATE ROLE $DB_USER LOGIN PASSWORD '$DB_PASS' NOSUPERUSER NOCREATEROLE CREATEDB;
CREATE DATABASE $DB_NAME OWNER $DB_USER ENCODING 'UTF8' TEMPLATE template0;
SQL
  chown root:999 "$INIT_SQL"; chmod 640 "$INIT_SQL"
  echo "数据库初始化配置就绪（$ADMIN_ENV / $INIT_SQL，不回显）"
elif [[ -f "$ADMIN_ENV" && -f "$INIT_SQL" ]]; then
  echo "数据库初始化配置已存在，跳过"
else
  echo "db-admin.env 与 initdb 脚本应成对存在（当前只有其一）；如需重建请删除两者后重跑（已有数据卷不受影响）" >&2
  exit 1
fi

# ---------- 4. QA TLS（内部验收 CA；已有则跳过，正式证书就绪后替换本目录） ----------
say "QA TLS（内部验收证书）"
if [[ ! -f "$ETC/tls/privkey.pem" ]]; then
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
  openssl x509 -in leaf.pem -noout -subject -dates -ext subjectAltName
  cd / && rm -rf "$TMP"
  echo "QA 证书就绪（公钥证书在 $ROOT/tls-public/ 可复制到办公电脑）"
else
  echo "已存在，跳过（不覆盖）"
fi

# ---------- 5. Nginx 站点（渲染到 /etc/ish/<实例>/nginx.conf，由 compose 挂载） ----------
say "Nginx 站点"
NGX="$ETC/nginx.conf"
ISH_INSTANCE="$INST" ISH_DOMAIN="$DOMAIN" ISH_LISTEN_ADDR="0.0.0.0" \
  envsubst '${ISH_INSTANCE} ${ISH_DOMAIN} ${ISH_LISTEN_ADDR}' < "$SELF/nginx/ish.conf.template" > "$NGX"
chmod 644 "$NGX"
grep -q "server_name $DOMAIN;" "$NGX" && grep -q "ssl_reject_handshake on;" "$NGX"

# ---------- 6. systemd 定时/告警单元与工具 ----------
say "systemd 单元"
for u in ish-backup@.service ish-backup@.timer ish-watch@.service ish-watch@.timer ish-alert@.service; do
  install -m 644 -o root -g root "$SELF/systemd/$u" /etc/systemd/system/
done
install -m 755 -o root -g root "$SELF/ish-alert" /usr/local/sbin/ish-alert
install -m 755 -o root -g root "$SELF/ish-cloud-ctl" /usr/local/sbin/ish-cloud-ctl
systemctl daemon-reload
mkdir -p /var/lib/ish/alerts
touch /var/log/ish-alerts.log && chmod 640 /var/log/ish-alerts.log
# 定时器在首次部署成功后由 ish-cloud-ctl 启用（避免未部署时产生告警）

# ---------- 7. 日志限额（journald 500MB；容器日志由 docker json-file 限额） ----------
say "日志限额"
mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=500M\n' > /etc/systemd/journald.conf.d/90-ish.conf
systemctl restart systemd-journald || true

say "完成"
echo "环境就绪：实例 $INST，域名 $DOMAIN（仅宿主 127.0.0.1 发布），下一步：ish-cloud-ctl $INST deploy <发行版tar.gz> <sha256> --first"
