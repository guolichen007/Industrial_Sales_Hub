# ISH-CLOUD 单机云部署（Docker Compose：nginx → gunicorn → PostgreSQL，Ubuntu 24.04）

> ISH-CLOUD-R01 交付。冻结基线 `feature/rc3-two-boards @ 899ad6c` 之上的云部署适配（C01–C07）。
> 原则：同源部署（与 ADR-001/ADR-003 一致）；复用 Windows 冻结基线的备份/恢复/升级状态机
> （`manage.py ish_backup / ish_restore / ish_upgrade / ish_verify_backup`，format 2）；
> 不引入 Redis、消息队列、对象存储等中间件。仅 Nginx 端口发布（且只到宿主回环）。

## 目录
```
infra/cloud/
  README.md                本文件
  env.example              实例环境模板（CLOUD 生产安全参数；服务器 /etc/ish/<实例>/app.env，0640）
  requirements.lock        运行时依赖全量锁定（== 固定版本 + --hash=sha256，pip --require-hashes）
  compose.cloud.yml        db/api/nginx 三容器（持久卷、日志/内存限额、端口仅回环）
  Dockerfile.backend       前端构建 + 后端运行（依赖锁定、PG16 客户端同版本、内置字体）
  nginx/ish.conf.template  精确域名站点：未知 Host 拒绝、仅 HTTPS、可信代理头覆盖写入
  systemd/                 备份定时（02:30 每日 + 补做）、巡检定时（30 分钟）、告警单元
  postgres/90-ish.conf     参考（PostgreSQL 内存参数已内联到 compose command；保留文档用）
  ish-cloud-setup.sh       服务器环境初始化（root，幂等：Docker/Compose、Swap、目录、env、QA TLS、Nginx、systemd）
  ish-cloud-ctl            实例控制：status/doctor/manage/backup*/restore*/deploy/rollback-release/logs
  ish-alert                告警落盘（/var/log/ish-alerts.log + 状态文件；可选邮件）
  qa/run_cloud_e2e.py      内部验收：冻结基线 E2E 跑在 CLOUD 上（SSH 隧道 + 真实浏览器 + 证书密钥钉扎）
  qa/stress_quote_pdf.py   30 份连续 PDF + 3 人并发 + 服务器资源/OOM 采样
  qa/render_fixture_quote.py  固定数据报价 PDF（供负责人与 Windows 冻结基线输出对比）
```

## 架构与端口（C01–C07）
- nginx 容器发布 **宿主 127.0.0.1:80/443**（内部验收经 SSH 隧道访问，不暴露公网；正式公网切换单独批准后改发布地址并核对安全组/DNS/证书）；未知 Host 返回 444 / 拒绝 TLS 握手；HTTP 仅 301 到 HTTPS。
- api 容器 gunicorn **2 workers × gthread 4**（资源策略；可经 compose 调整），仅内部网络可达；`mem_limit 850m`、`pids_limit`、日志 json-file 限额（C07）。
- db 容器 postgres:16：`shared_buffers=192MB / max_connections=60 / work_mem=4MB …`（2 核 1.7GiB + 2GB Swap 预算，参数内联 compose command）；仅内部网络；`mem_limit 500m`。
- **初始化账户与应用账户分离（C02）**：POSTGRES_USER=postgres（超级用户，口令仅在宿主 `/etc/ish/<实例>/db-admin.env`，root 0600，不进 app.env/Git）；
  initdb 脚本（`/etc/ish/<实例>/db-init/01-app-role.sql`，仅首次建卷执行）创建应用角色 `ish_<实例>_app`（NOSUPERUSER/NOCREATEROLE/CREATEDB）与数据库。
- **备份/恢复复用（C03）**：`manage.py ish_backup`（format 2：维护窗口 + advisory 锁 + pg_dump + private 快照 + manifest/SHA256）落 `/backups`（绑定宿主 `/srv/ish/<实例>/backups`）；
  恢复演练 `ish_verify_backup --restore-to-db`（临时库自动撤销）；正式恢复 `ish_restore`（staging + 原子改名 + 失败回退）。备份失败/巡检异常 → systemd OnFailure → `ish-alert`。
- **依赖锁定与 PG 客户端（C04）**：`requirements.lock`（--require-hashes）；pg_dump/pg_restore/psql 从同版本 `postgres:16`（debian）镜像抽取（与数据库主版本一致，备份可与 Windows 16.x 互通）。
- **PDF 字体（C05）**：不装系统字体；使用仓库内置字体（`backend/fonts/SHA256SUMS` 固定），与 Windows 冻结基线输出一致。
- **可信代理头（C06）**：Nginx 覆盖写入 `X-Forwarded-Proto/X-Real-IP/X-Forwarded-For`；应用 `ISH_TRUSTED_PROXY_IPS=172.28.0.0/24` 只信任内部网络（客户端伪造无效）；登录限速/审计按真实客户端 IP。
- **CLOUD 生产安全参数（C01）**：见 backend/config/settings.py —— 精确域名、CSRF https 来源、Secure Cookie、HSTS 1 年、`check --deploy` 零告警（tests/test_cloud_r01.py 验证）。

## 首次部署（服务器 root）
```bash
sudo bash infra/cloud/ish-cloud-setup.sh <实例> --release-dir <解压后的发行版目录> \
     [--subnet 172.29.0.0/24] [--allow <验收来源 IPv4>]
sudo ish-cloud-ctl <实例> deploy <发行版tar.gz> <sha256> --first
sudo ish-cloud-ctl <实例> doctor
```
发行版 tar.gz 在办公电脑打包（不含 .git/evidence/私有样张/node_modules/.venv），SHA256 与回执一并提供。

## R02-P5 多实例与公网入口（ish-cloud-ctl v6）
- 实例参数 `/etc/ish/<实例>/instance.env`（`ISH_SUBNET`、`ISH_ACME_WEBROOT`），ctl 导出 `ISH_INSTANCE` 后调用 compose；
  compose 不再硬编码 qa 路径/镜像/env_file/子网，数据库卷 `ish-<实例>_pgdata`、私有文件卷 `ish-<实例>_appdata`、宿主备份目录 `/srv/ish/<实例>/backups` 三者独立。
- 实例名含连字符时数据库标识自动转换为下划线（`ish_<实例标识>`/`ish_<实例标识>_app`）。
- 同一主机同时只有一个实例持有公网 80/443：新实例首次部署时若端口已被占用，只启动 db/api（内部健康检查）；
  验收就绪后 `ish-cloud-ctl <新实例> cutover --from <旧实例>` 受控切换（失败自动切回），`cutback` 回切；旧实例 db/api/数据卷保持不动。
- `healthz` 按证书类型选择信任根：QA 私有 CA 签发 → 只信任该 CA；Let's Encrypt → 系统信任库（修复 v5 固定 QA CA 与正式证书冲突）。
- 证书：`tls-issue` 首次签发（webroot HTTP-01）；certbot deploy-hook `ish-tls-sync.sh` 对每个使用该域名的实例 `tls-sync --reload`，
  并核对 nginx 实际出示证书序列号与文件一致（不一致则重启 nginx 容器，仍不一致即失败告警）。
- `seed_entities` / `init_admin` 失败立即终止部署；切换发行版前任何失败都不改 `current`（失败发行版改名 `.failed-*`）；
  `rollback-release` 回到切换前记录的 `previous`（不再按目录时间猜测），`--with-data` 同时恢复该次升级前备份。
- setup 不再无条件 `systemctl restart docker`：daemon.json 已存在不改；新建时若有运行中的容器则拒绝重启并提示维护窗口。

## 日常运维
```bash
ish-cloud-ctl <实例> status / doctor / logs
ish-cloud-ctl <实例> backup / backup-verify <目录> / backup-drill <目录> / restore <目录>
ish-cloud-ctl <实例> deploy <tar> <sha256>          # 升级：备份→演练→迁移→切换→健康检查
ish-cloud-ctl <实例> rollback-release [--with-data]  # 发行版回退（默认数据不回退）
ish-cloud-ctl <实例> cutover --from <实例> / cutback  # 公网入口受控切换
```

## 内部技术验收（办公电脑）
1. 隧道：`/c/Windows/System32/OpenSSH/ssh.exe -N -L 443:127.0.0.1:443 ish-cloud`
2. `qa/run_cloud_e2e.py`（冻结基线 E2E 完整业务流 + 真实浏览器 + QA 证书 SPKI 钉扎 + curl QA-CA 双路径校验）
3. `qa/stress_quote_pdf.py`（30 连续 PDF + 3 并发 + 服务器资源/OOM 采样）
4. 重启持久化：受控重启后 `doctor` + 数据抽查；重复 `deploy` 验证升级路径；`backup-drill` 验证隔离恢复与撤销。
5. 与 Windows 冻结基线对比：`qa/render_fixture_quote.py` 两端输出由项目负责人比对。

## 边界
- 不触碰安全组/DNS/备案；正式公网切换与生产数据导入单独批准。
- 备份目录含全部业务数据：宿主 0700 root；app.env/db-admin.env 永不进入 Git 与发行包。
- QA 证书 CA 私钥在服务器 `/etc/ish/<实例>/tls/`（600 root），仅内部验收；正式证书就绪后替换同目录并重建 nginx 容器。
