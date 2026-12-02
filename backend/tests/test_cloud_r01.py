"""ISH-CLOUD-R01：CLOUD 运行模式与云部署配置（不改变 DEMO / LAN 行为）。

C01 CLOUD 生产安全参数：HTTPS Cookie、HSTS（1 年、不含子域名、不 preload）、只信任回环代理的 X-Forwarded-Proto、
    精确域名（禁止 * 与 .前缀通配）、CSRF 可信来源必须为 https 且属于 ALLOWED_HOSTS、check --deploy 无告警；
C06 可信代理头：只有直接对端是受信代理（默认回环）时才采用 Nginx 写入的 X-Real-IP；客户端伪造无效；LAN/DEMO 不启用；
C07 CLOUD 多 worker 下不使用多进程不安全的 RotatingFileHandler（日志交 journald 限额）；
C04/C05 部署清单静态检查：运行时依赖锁定与 requirements.txt 一致、PG 客户端主版本 16、不设置 PDF_FONT_PATH（使用仓库内置字体）。
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
CLOUD = REPO / "infra" / "cloud"
# 分组（可重复执行入口）：
#   静态组 -m static：读取候选源码树 infra/cloud 资产（本机候选树执行；运行镜像不含 infra/，环境不适用时 skip 并注明原因）
#   运行时组 -m "not static"：settings 子进程探测/中间件/部署检查/DB 用例（生产容器内执行，需 PostgreSQL）
# 注意：skipif 必须作为独立装饰器叠加（mark(x) 传参不执行 skipif），故用两个装饰器组合
STATIC = pytest.mark.static
STATIC_SKIP = pytest.mark.skipif(not CLOUD.exists(), reason="静态检查需候选源码树 infra/cloud（本机执行）")
PROBE = r"""
import json, django, os
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
from django.conf import settings
django.setup()
print("JSON=" + json.dumps({
  "mode": settings.MODE, "https": settings.HTTPS_ENABLED, "session_secure": settings.SESSION_COOKIE_SECURE,
  "csrf_secure": settings.CSRF_COOKIE_SECURE, "hsts": getattr(settings, "SECURE_HSTS_SECONDS", 0),
  "hsts_sub": getattr(settings, "SECURE_HSTS_INCLUDE_SUBDOMAINS", False), "hsts_preload": getattr(settings, "SECURE_HSTS_PRELOAD", False),
  "proxy_header": getattr(settings, "SECURE_PROXY_SSL_HEADER", None), "trusted_proxies": settings.TRUSTED_PROXY_IPS,
  "handlers": sorted(settings.LOGGING["handlers"]), "debug": settings.DEBUG, "hosts": settings.ALLOWED_HOSTS,
  "seed": settings.DEMO_SEED_ALLOWED, "mw0": settings.MIDDLEWARE[0]}))
"""
DOMAIN = "www.work.bolenteck.com"


def _env(tmp_path, **env):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("ISH_", "DJANGO_", "PDF_"))}
    e.update({"ISH_MODE": "CLOUD", "DJANGO_SECRET_KEY": "A1b2C3d4E5f6G7h8I9j0-" * 3, "DJANGO_ALLOWED_HOSTS": DOMAIN,
              "DJANGO_CSRF_TRUSTED_ORIGINS": f"https://{DOMAIN}", "DATA_DIR": str(tmp_path),
              "DATABASE_URL": os.environ.get("DATABASE_URL", "postgres://u:p@127.0.0.1:5432/x")})
    e.update(env)
    return e


def _settings(tmp_path, **env):
    r = subprocess.run([sys.executable, "-c", PROBE], cwd=str(BACKEND), env=_env(tmp_path, **env), capture_output=True, text=True)
    if r.returncode != 0:
        return {"error": (r.stderr or r.stdout)[-600:]}
    return json.loads(r.stdout.split("JSON=", 1)[1])


def test_cloud_defaults_are_production_safe(tmp_path):
    s = _settings(tmp_path)
    assert "error" not in s, s
    assert s["mode"] == "CLOUD" and s["https"] and s["session_secure"] and s["csrf_secure"] and not s["debug"] and not s["seed"]
    assert s["hsts"] == 31536000 and not s["hsts_sub"] and not s["hsts_preload"]
    assert s["proxy_header"] == ["HTTP_X_FORWARDED_PROTO", "https"]
    assert s["trusted_proxies"] == ["127.0.0.1", "::1"]
    assert s["hosts"] == [DOMAIN]
    assert s["handlers"] == ["console"]  # 多 worker：不写多进程不安全的轮转文件，交 journald 限额
    assert s["mw0"] == "apps.common.middleware.TrustedProxyMiddleware"


def test_cloud_file_log_is_opt_in(tmp_path):
    assert _settings(tmp_path, ISH_FILE_LOG="1")["handlers"] == ["console", "file"]


@pytest.mark.parametrize("env,msg", [
    ({"DJANGO_ALLOWED_HOSTS": "*"}, "*"),
    ({"DJANGO_ALLOWED_HOSTS": ".bolenteck.com"}, "精确域名"),
    ({"DJANGO_CSRF_TRUSTED_ORIGINS": f"http://{DOMAIN}"}, "https"),
    ({"DJANGO_CSRF_TRUSTED_ORIGINS": "https://evil.example"}, "ALLOWED_HOSTS"),
    ({"DJANGO_CSRF_TRUSTED_ORIGINS": f"https://*.{DOMAIN}"}, "https"),
    ({"DJANGO_DEBUG": "1"}, "DEBUG"),
    ({"DJANGO_SECRET_KEY": "short"}, "SECRET_KEY"),
    ({"DATABASE_URL": ""}, "PostgreSQL"),
    ({"ISH_TRUSTED_PROXY_IPS": "0.0.0.0/0"}, "ISH_TRUSTED_PROXY_IPS"),
])
def test_cloud_refuses_unsafe_settings(tmp_path, env, msg):
    assert msg in _settings(tmp_path, **env).get("error", ""), env


def test_lan_and_demo_unchanged(tmp_path):
    lan = _settings(tmp_path, ISH_MODE="LAN", DJANGO_ALLOWED_HOSTS="10.0.0.5", DJANGO_CSRF_TRUSTED_ORIGINS="")
    assert "error" not in lan, lan
    assert lan["trusted_proxies"] == [] and lan["proxy_header"] is None and lan["handlers"] == ["console", "file"]
    assert lan["hsts"] == 0 and not lan["https"]
    # LAN 的 ALLOWED_HOSTS 仍允许 .前缀（局域网域名后缀），CLOUD 的精确域名约束不外溢到 LAN
    lan2 = _settings(tmp_path, ISH_MODE="LAN", DJANGO_ALLOWED_HOSTS=".corp.internal", DJANGO_CSRF_TRUSTED_ORIGINS="")
    assert "error" not in lan2, lan2


def test_cloud_check_deploy_has_no_warnings(tmp_path):
    r = subprocess.run([sys.executable, "manage.py", "check", "--deploy", "--fail-level", "WARNING"], cwd=str(BACKEND),
                       env=_env(tmp_path), capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout + r.stderr)[-800:]


# ---------------------------------------------------------------- C06 可信代理头
def _mw(trusted, meta):
    import ipaddress

    from django.test import RequestFactory

    from apps.common.middleware import TrustedProxyMiddleware

    seen = {}

    def view(request):
        seen["ip"] = request.META.get("REMOTE_ADDR")
        return None

    parsed = set()
    for raw in trusted:
        parsed.add(ipaddress.ip_network(raw, strict=False) if "/" in raw else ipaddress.ip_address(raw))
    mw = TrustedProxyMiddleware(view)
    mw.trusted = parsed
    req = RequestFactory().get("/healthz", **meta)
    mw(req)
    return seen["ip"]


def test_real_ip_only_from_trusted_proxy():
    t = ["127.0.0.1", "::1"]
    assert _mw(t, {"REMOTE_ADDR": "127.0.0.1", "HTTP_X_REAL_IP": "203.0.113.9"}) == "203.0.113.9"
    assert _mw(t, {"REMOTE_ADDR": "::1", "HTTP_X_REAL_IP": "2001:db8::7"}) == "2001:db8::7"
    # 非受信对端（直连应用端口）伪造的头无效
    assert _mw(t, {"REMOTE_ADDR": "198.51.100.4", "HTTP_X_REAL_IP": "203.0.113.9"}) == "198.51.100.4"
    # 非法值 / 多值 / 空值无效
    assert _mw(t, {"REMOTE_ADDR": "127.0.0.1", "HTTP_X_REAL_IP": "203.0.113.9, 10.0.0.1"}) == "127.0.0.1"
    assert _mw(t, {"REMOTE_ADDR": "127.0.0.1", "HTTP_X_REAL_IP": "<script>"}) == "127.0.0.1"
    assert _mw(t, {"REMOTE_ADDR": "127.0.0.1"}) == "127.0.0.1"
    # 未配置受信代理（LAN/DEMO 默认）：完全不生效
    assert _mw([], {"REMOTE_ADDR": "127.0.0.1", "HTTP_X_REAL_IP": "203.0.113.9"}) == "127.0.0.1"
    # 受信网段（Docker compose 内部网络中的 nginx 容器）
    assert _mw(["172.28.0.0/24"], {"REMOTE_ADDR": "172.28.0.5", "HTTP_X_REAL_IP": "203.0.113.9"}) == "203.0.113.9"
    assert _mw(["172.28.0.0/24"], {"REMOTE_ADDR": "172.29.0.5", "HTTP_X_REAL_IP": "203.0.113.9"}) == "172.29.0.5"


@pytest.mark.django_db
def test_login_failure_audit_records_client_ip_behind_proxy(settings, users):
    from django.test import Client

    from apps.audit.models import AuditEvent

    settings.TRUSTED_PROXY_IPS = ["127.0.0.1"]
    c = Client(REMOTE_ADDR="127.0.0.1")
    c.get("/api/auth/csrf/")
    tok = c.cookies["csrftoken"].value
    body = json.dumps({"username": "leader", "password": "wrong-password"})
    r = c.post("/api/auth/login/", body, content_type="application/json", HTTP_X_CSRFTOKEN=tok, HTTP_X_REAL_IP="203.0.113.77")
    assert r.status_code == 400
    ev = AuditEvent.objects.filter(action="login_failed").latest("id")
    assert ev.ip == "203.0.113.77"
    r = c.post("/api/auth/login/", body, content_type="application/json", HTTP_X_CSRFTOKEN=tok, HTTP_X_REAL_IP="203.0.113.77",
               REMOTE_ADDR="198.51.100.4")
    assert AuditEvent.objects.filter(action="login_failed").latest("id").ip == "198.51.100.4"


# ---------------------------------------------------------------- 部署清单静态检查
def _lock():
    pins = {}
    for line in (CLOUD / "requirements.lock").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Za-z0-9_.\-\[\]]+)==([^\s;\\]+)", line.strip())
        if m:
            pins[re.sub(r"\[.*\]", "", m.group(1)).lower().replace("_", "-")] = m.group(2)
    return pins


@STATIC
@STATIC_SKIP

def test_runtime_lock_matches_requirements_and_is_hashed():
    text = (CLOUD / "requirements.lock").read_text(encoding="utf-8")
    pins = _lock()
    req = {}
    for line in (BACKEND / "requirements.txt").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Za-z0-9_.\-\[\]]+)==([^\s#]+)", line.strip())
        if m:
            req[re.sub(r"\[.*\]", "", m.group(1)).lower().replace("_", "-")] = m.group(2)
    for name in ["django", "djangorestframework", "psycopg", "reportlab", "pillow", "openpyxl", "xlrd", "gunicorn"]:
        assert pins.get(name) == req[name], (name, pins.get(name), req[name])
    # Windows 专用与测试依赖不进入云运行时
    for name in ["waitress", "pytest", "pytest-django"]:
        assert name not in pins, name
    # 每个包都带 sha256（pip --require-hashes）
    blocks = [b for b in re.split(r"\n(?=[A-Za-z0-9])", text) if re.match(r"^[A-Za-z0-9]", b)]
    assert blocks and all("--hash=sha256:" in b for b in blocks)

@STATIC
@STATIC_SKIP


def test_cloud_env_template_is_safe():
    env = (CLOUD / "env.example").read_text(encoding="utf-8")
    keys = dict(line.split("=", 1) for line in env.splitlines() if line and not line.startswith("#") and "=" in line)
    assert keys["ISH_MODE"] == "CLOUD" and keys.get("DJANGO_DEBUG", "0") == "0"
    assert "PDF_FONT_PATH" not in keys  # 使用仓库内置并校验和固定的字体，保证与 Windows 输出一致
    assert keys["DJANGO_ALLOWED_HOSTS"] == DOMAIN and keys["DJANGO_CSRF_TRUSTED_ORIGINS"] == f"https://{DOMAIN}"
    assert "<" in keys["DJANGO_SECRET_KEY"]  # 只有占位符，不含真实密钥


@STATIC
@STATIC_SKIP
def test_nginx_exact_domain_and_trusted_headers():
    conf = (CLOUD / "nginx" / "ish.conf.template").read_text(encoding="utf-8")
    assert "server_name ${ISH_DOMAIN};" in conf   # 精确域名站点（80 跳转 + 443）
    assert "server_name _;" in conf                # 未知 Host 拒绝段
    assert "listen ${ISH_LISTEN_ADDR}:443 ssl default_server;" in conf and "ssl_reject_handshake on;" in conf
    assert "listen ${ISH_LISTEN_ADDR}:80 default_server;" in conf and "return 444;" in conf
    assert "proxy_set_header X-Forwarded-Proto $scheme;" in conf
    assert "proxy_set_header X-Real-IP $remote_addr;" in conf
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in conf  # 覆盖而非追加客户端值
    assert "$proxy_add_x_forwarded_for" not in conf
    assert "proxy_pass http://api:8000;" in conf            # compose 内部服务名；api 未对外发布
    assert "ssl_protocols TLSv1.2 TLSv1.3;" in conf
    assert "client_max_body_size 25m;" in conf


@STATIC
@STATIC_SKIP
def test_compose_cloud_static_checks():
    comp = (CLOUD / "compose.cloud.yml").read_text(encoding="utf-8")
    # 公网模式（OWNER 批准 2026-12-01，R01-C）：80/443 发布到宿主全部地址；
    # QA 业务由 nginx include ish-allow.conf 严格来源限制保护（白名单外 403），ACME webroot 单独挂载；
    # PostgreSQL 不对外发布
    assert '"80:80"' in comp and '"443:443"' in comp
    assert '"127.0.0.1:443:443"' not in comp
    assert "ish-allow.conf" in comp and "webroot" in comp
    assert '"5432:5432"' not in comp
    # 日志限制与持久卷
    assert "max-size" in comp and "max-file" in comp
    assert "pgdata" in comp and "appdata" in comp and "/backups" in comp
    # 受信代理网段（仅 compose 内部网络的 nginx 可写入转发头）
    assert "172.28.0.0/24" in comp
    # 内存限制（2 核 1.7GiB + 2GB Swap 预算）
    assert "mem_limit" in comp and "pids_limit" in comp


@STATIC
@STATIC_SKIP
def test_dockerfile_pins_pg_client_16_and_bundled_fonts():
    df = (CLOUD / "Dockerfile.backend").read_text(encoding="utf-8")
    assert "postgres:16" in df                       # 从同版本镜像抽取 pg_dump/pg_restore/psql（与服务器主版本一致）
    assert "pg_dump" in df and "pg_restore" in df and "psql" in df
    assert "fonts-noto-cjk" not in df                # 不装系统字体：使用仓库内置并校验和固定的字体
    assert "backend/fonts" in df
    assert "require-hashes" in df
    assert "tzdata" in df                            # USE_TZ + Asia/Shanghai 需要 zoneinfo
    assert "--workers 2" in df and "--worker-class gthread" in df   # 初始 2 workers（与资源策略一致）
