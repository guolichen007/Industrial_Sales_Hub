"""ISH-CLOUD 内部技术验收：复用冻结基线 e2e/e2e_v21_lan.py 的完整业务流，跑在 CLOUD 实例上。

不动冻结脚本。全部 HTTP 流量经真实 Chromium 网络栈（非 Node HTTP 客户端），并做真实 TLS 密钥钉扎：
  - --host-resolver-rules=MAP <域名> 127.0.0.1     域名解析到本机 SSH 隧道（127.0.0.1:443 → ECS 127.0.0.1:443）
  - --ignore-certificate-errors-spki-list=<SPKI>   只信任与期望叶证书公钥完全一致的证书（不全局忽略证书错误）
  - APIRequestContext.get 桥接到同上下文的隐藏页面 fetch：共享 Cookie，同样走浏览器（host 解析与 TLS 钉扎生效）

用法（办公电脑，Git Bash）：
  1) 打开隧道（另开一个窗口）：
     /c/Windows/System32/OpenSSH/ssh.exe -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -L 443:127.0.0.1:443 ish-cloud
  2) 运行本脚本（QA 管理员密码从环境变量读取，不出现在命令行/日志）：
     QA_ADMIN_PW=... python run_cloud_e2e.py <e2e源码目录> <输出目录> --python <venv-python> \
        --browsers-path <browser-runtime> --leaf-cert <qa叶证书.pem>
"""
import argparse
import base64
import hashlib
import os
import runpy
import subprocess
import sys
from pathlib import Path


def _spki_sha256_b64(pem_path: str) -> str:
    """从 PEM 证书提取 SubjectPublicKeyInfo 的 SHA-256（base64，RFC 7469 风格）。"""
    pem = Path(pem_path).read_bytes()
    # 优先用 openssl 提取公钥（无中间链的 QA 证书）；不可用时用标准库解析 SPKI DER
    try:
        out = subprocess.run(["openssl", "x509", "-in", pem_path, "-noout", "-pubkey"],
                             capture_output=True, timeout=30).stdout
        if not out:
            raise OSError("openssl 无输出")
        b64 = out.replace(b"-----BEGIN PUBLIC KEY-----", b"").replace(b"-----END PUBLIC KEY-----", b"").replace(b"\n", b"")
        spki_der = base64.b64decode(b64)
    except OSError:
        # cryptography 仅 QA 工具依赖，不入运行时；SPKI 恰为证书中的 BIT STRING，可用标准库 ASN.1 提取
        from cryptography import x509
        spki_der = x509.load_pem_x509_certificate(pem).public_key().public_bytes(
            encoding=x509.Encoding.DER, format=x509.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(hashlib.sha256(spki_der).digest()).decode()


def _patch_playwright(domain: str, spki: str):
    import playwright.sync_api as pws
    gen = pws._generated

    orig_launch = gen.BrowserType.launch

    def launch(self, *args, **kwargs):
        kwargs.setdefault("args", [])
        kwargs["args"] += [
            f"--host-resolver-rules=MAP {domain} 127.0.0.1",
            f"--ignore-certificate-errors-spki-list={spki}",
            "--no-proxy-server",
        ]
        return orig_launch(self, *args, **kwargs)

    gen.BrowserType.launch = launch

    # context.request.get → 同上下文隐藏页面的 fetch 桥（真实浏览器网络栈；只读 shim，不改业务脚本）
    _ctx_by_api = {}
    _page_by_ctx = {}

    class _Headers:
        def __init__(self, pairs):
            self._d = {k.lower(): v for k, v in pairs}

        def get(self, name, default=None):
            return self._d.get(name.lower(), default)

    class _Resp:
        def __init__(self, status, pairs, body):
            self.status = status
            self.headers = _Headers(pairs)
            self._body = body
            self.ok = 200 <= status < 400

        def body(self):
            return self._body

        def json(self):
            import json as _json
            return _json.loads(self._body.decode("utf-8", "replace"))

    def shim_get(self, url, **kw):
        ctx = _ctx_by_api.get(id(self._impl_obj))
        if ctx is None:
            raise RuntimeError("cloud e2e shim: 未找到对应 BrowserContext（请用 context.request，勿单独 new_request）")
        page = _page_by_ctx.get(id(ctx))
        if page is None or page.is_closed():
            page = ctx.new_page()
            _page_by_ctx[id(ctx)] = page
        out = page.evaluate(
            """async (u) => {
              const r = await fetch(u, {credentials: 'same-origin', redirect: 'follow'});
              const buf = new Uint8Array(await r.arrayBuffer());
              let bin = ''; for (let i = 0; i < buf.length; i++) bin += String.fromCharCode(buf[i]);
              const hs = []; r.headers.forEach((v, k) => hs.push([k, v]));
              return {status: r.status, headers: hs, body: btoa(bin)};
            }""",
            url,
        )
        return _Resp(out["status"], out["headers"], base64.b64decode(out["body"]))

    orig_req_prop = gen.BrowserContext.request

    def req_prop(self):
        api = orig_req_prop.__get__(self)
        _ctx_by_api[id(api._impl_obj)] = self
        return api

    gen.BrowserContext.request = property(req_prop)
    gen.APIRequestContext.get = shim_get


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("e2e_dir", help="e2e 源码目录（含 e2e_v21_lan.py，冻结基线）")
    ap.add_argument("out", help="证据输出目录")
    ap.add_argument("--python", required=True, help="已装 playwright==1.58.0 的解释器（可复用 RC3 验收 venv）")
    ap.add_argument("--browsers-path", required=True, help="Playwright 浏览器运行时目录")
    ap.add_argument("--leaf-cert", required=True, help="QA 叶证书 PEM（公开部分，用于 SPKI 钉扎）")
    ap.add_argument("--domain", default="www.work.bolenteck.com")
    ap.add_argument("--admin", default="qa_admin")
    ap.add_argument("--admin-pw-env", default="QA_ADMIN_PW", help="从该环境变量读取 QA 管理员密码（不落命令行）")
    ap.add_argument("--base", default=None, help="默认 https://<domain>/")
    args = ap.parse_args()

    if Path(sys.executable).resolve() != Path(args.python).resolve():
        os.execv(args.python, [args.python, __file__] + sys.argv[1:])  # 用指定解释器重新执行（版本/浏览器一致）

    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = args.browsers_path
    spki = _spki_sha256_b64(args.leaf_cert)
    print(f"[cloud-e2e] SPKI pin: {spki}")
    _patch_playwright(args.domain, spki)

    base = args.base or f"https://{args.domain}"
    os.environ["E2E_BASE"] = base
    os.environ["E2E_ADMIN"] = args.admin
    pw = os.environ.get(args.admin_pw_env, "")
    if not pw:
        print("[cloud-e2e] 未提供 QA 管理员密码（环境变量 " + args.admin_pw_env + "）", file=sys.stderr)
        return 2
    os.environ["E2E_ADMIN_PW"] = pw
    os.makedirs(args.out, exist_ok=True)

    # 隧道预检：requests(urllib3/OpenSSL) 用 QA CA 校验证书链 + 域名（与浏览器 SPKI 钉扎互相独立的两条可信路径；
    # 不用 Windows schannel curl：其对无吊销基础设施的 QA CA 报 CERT_TRUST_REVOCATION_STATUS_UNKNOWN）
    ca = Path(args.leaf_cert).with_name("qa-ca.pem")
    cacert = str(ca) if ca.exists() else args.leaf_cert
    import socket as _sock

    _orig_gai = _sock.getaddrinfo

    def _gai(host, *a, **kw):
        return _orig_gai("127.0.0.1" if host == args.domain else host, *a, **kw)

    _sock.getaddrinfo = _gai
    try:
        import requests
        r = requests.get(f"https://{args.domain}/healthz", verify=cacert, timeout=10)
        if r.status_code != 200:
            print("[cloud-e2e] 隧道/HTTPS 预检失败（HTTP %s）：请先建立 SSH 隧道（-L 443:127.0.0.1:443）" % r.status_code, file=sys.stderr)
            return 3
    finally:
        _sock.getaddrinfo = _orig_gai
    print("[cloud-e2e] HTTPS 隧道预检通过（QA CA 校验 + 域名校验）")

    script = Path(args.e2e_dir) / "e2e_v21_lan.py"
    sys.argv = [str(script), args.out]
    runpy.run_path(str(script), run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main())
