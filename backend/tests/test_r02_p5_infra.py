"""R02-P5：云部署基础设施静态检查（多实例参数化、失败即终止、证书信任根、回滚路径、白名单、续期重载）。
读取候选源码树 infra/cloud（运行镜像不含 infra/，环境不适用时 skip）。"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CLOUD = REPO / "infra" / "cloud"
pytestmark = pytest.mark.skipif(not CLOUD.exists(), reason="静态检查需候选源码树 infra/cloud（本机/CI 执行）")


def _read(name):
    return (CLOUD / name).read_text(encoding="utf-8")


def test_P5_01_compose_has_no_hardcoded_qa_instance():
    comp = _read("compose.cloud.yml")
    body = "\n".join(l for l in comp.splitlines() if not l.lstrip().startswith("#"))
    assert "/etc/ish/qa" not in body and "/srv/ish/qa" not in body and "ish-qa/api" not in body
    assert "image: ish-${ISH_INSTANCE}/api:current" in body
    assert "/etc/ish/${ISH_INSTANCE}/app.env" in body and "/etc/ish/${ISH_INSTANCE" in body
    assert "${ISH_INSTANCE:?" in body  # 未经 ctl 调用直接失败，不会落到错误实例
    assert "${ISH_SUBNET:-172.28.0.0/24}" in body  # 实例子网参数化（qa 默认兼容）
    assert "${ISH_ACME_WEBROOT:?" in body
    # 数据库、私有文件、备份独立持久化
    assert "pgdata:/var/lib/postgresql/data" in body and "appdata:/data" in body and "/srv/ish/${ISH_INSTANCE}/backups:/backups" in body


def test_P5_02_ctl_version_bumped_and_instance_validated():
    ctl = _read("ish-cloud-ctl")
    m = re.search(r"^# ISH_CTL_VERSION=(\d+)", ctl, re.M)
    assert m and int(m.group(1)) >= 6
    assert 'export ISH_INSTANCE="$INST" ISH_SUBNET ISH_ACME_WEBROOT' in ctl
    assert "^[a-z][a-z0-9-]{0,15}$" in ctl


def test_P5_03_seed_and_init_admin_failures_abort():
    ctl = _read("ish-cloud-ctl")
    for line in ctl.splitlines():
        code = line.split("#", 1)[0]  # 只检查代码，不检查注释文字
        if "seed_entities" in code or "init_admin" in code:
            assert "|| true" not in code, line
    assert "init_admin --username qa_admin --if-missing" in ctl


def test_P5_04_healthz_trust_root_follows_certificate():
    ctl = _read("ish-cloud-ctl")
    # 不再固定 --cacert qa-ca.pem：证书由 QA 私有 CA 签发才只信任该 CA，否则走系统信任库（Let's Encrypt）
    assert 'curl -fsS -m 10 --resolve "$DOMAIN:443:127.0.0.1" --cacert "$CACERT"' not in ctl
    assert "tls_trust_args" in ctl and 'openssl verify -CAfile "$CACERT"' in ctl and "--capath /nonexistent" in ctl


def test_P5_05_rollback_uses_recorded_previous_release():
    ctl = _read("ish-cloud-ctl")
    assert "ls -dt \"$ROOT\"/releases/ish-*/" not in ctl  # 不再按目录时间猜测（失败发行版会被当成上一版）
    assert '$ROOT/previous' in ctl and ".failed-$ID" in ctl
    assert "--with-data" in ctl and ".pre-backup" in ctl
    # 迁移前失败恢复旧发行版运行
    assert "fail_pre" in ctl


def test_P5_06_setup_never_restarts_docker_unconditionally():
    setup = _read("ish-cloud-setup.sh")
    lines = [l.strip() for l in setup.splitlines()]
    idx = [i for i, l in enumerate(lines) if l == "systemctl restart docker"]
    assert idx, "仍需在空主机上首次配置时重启"
    for i in idx:
        ctx = "\n".join(lines[max(0, i - 8):i])
        assert "docker ps -q" in ctx  # 有运行中容器时不重启
    assert '/etc/docker/daemon.json 已存在：保持不变、不重启 docker' in setup


def test_P5_07_db_identifier_and_allowlist_generated():
    setup = _read("ish-cloud-setup.sh")
    assert 'DB_IDENT="${INST//-/_}"' in setup
    assert 'CREATE ROLE "$DB_USER"' in setup and 'CREATE DATABASE "$DB_NAME"' in setup
    assert "ish-allow.conf" in setup and "deny all;" in setup
    assert "--allow 只接受 IPv4/CIDR" in setup


def test_P5_08_renewal_hook_reloads_and_verifies_served_cert():
    setup = _read("ish-cloud-setup.sh")
    ctl = _read("ish-cloud-ctl")
    assert "renewal-hooks/deploy/ish-tls-sync.sh" in setup and "tls-sync --reload" in setup
    assert "served_serial" in ctl and "nginx -s reload" in ctl and "docker restart" in ctl
    # 原地覆盖写证书（保持 inode，单文件绑定挂载可见新内容）
    assert 'cat "$LINEAGE/fullchain.pem" > "$ETC/tls/fullchain.pem"' in ctl


def test_P5_10_public_mode_removes_allowlist_keeps_exact_host():
    setup = _read("ish-cloud-setup.sh")
    tpl = (CLOUD / "nginx" / "ish.conf.template").read_text(encoding="utf-8")
    assert "--public) PUBLIC=1" in setup and "--public 与 --allow 互斥" in setup
    # 公网模式：白名单文件变为无 allow/deny 的空规则，原白名单备份
    pub = setup.split("if [[ $PUBLIC -eq 1 ]]; then", 1)[1].split("elif", 1)[0]
    assert "deny all" not in pub.replace("grep -q '^deny all;'", "") and ".bak-" in pub
    # 任何模式都强制精确域名 + 未知 Host 拒绝
    assert 'grep -q "return 444;" "$NGX"' in setup and 'grep -q "ssl_reject_handshake on;" "$NGX"' in setup
    assert "server_name ${ISH_DOMAIN};" in tpl and "return 444;" in tpl and "ssl_reject_handshake on;" in tpl


def test_P5_11_restore_exit_trap_covers_signals_and_state():
    ctl = _read("ish-cloud-ctl")
    block = ctl.split("\nrestore)\n", 1)[1].split("\n  ;;\n", 1)[0]
    for sig in ("EXIT", "TERM", "INT", "HUP"):
        assert f"' {sig}" in block or f"'{sig}" in block or f" {sig}\n" in block or sig in block
    assert "trap 'restore_cleanup SIGTERM || true; exit 143' TERM" in block
    assert "ROLLBACK_FAILED)" in block and 'PH" == SWITCH*' in block  # 切换中/回退失败不自动启动
    assert "& \n" in block.replace("&\n", "& \n") and 'wait "$RPID"' in block  # 后台 + wait 才能即时响应信号
    assert (CLOUD / "tests" / "restore-trap-test.sh").exists()


def _real_bash():
    b = shutil.which("bash")
    if not b:
        return None
    try:
        r = subprocess.run([b, "-c", "echo ok"], capture_output=True, timeout=10)
    except Exception:
        return None
    return b if r.returncode == 0 and r.stdout.strip() == b"ok" else None  # 排除 Windows 上的 WSL 存根


@pytest.mark.skipif(_real_bash() is None, reason="需要可用的 bash（Windows WSL 存根不算）")
@pytest.mark.parametrize("script", ["ish-cloud-ctl", "ish-cloud-setup.sh"])
def test_P5_09_scripts_parse(script):
    r = subprocess.run([_real_bash(), "-n", str(CLOUD / script)], capture_output=True)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
