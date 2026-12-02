"""ISH-CLOUD 验收辅助：30 份连续报价 PDF + 3 人并发 + 服务器资源/OOM 监测（办公电脑执行）。

前置：冻结基线 E2E 已跑过一遍（本脚本复用其业务账号与项目数据：assistant 等用户，密码 Lan-2026-pass）。
用法（Git Bash，SSH 隧道已开 -L 443:127.0.0.1:443）：
  python stress_quote_pdf.py <输出目录> --domain www.work.bolenteck.com --ca <qa-ca.pem> [--seq 30 --conc 10]
证据输出：results.json（每份 PDF 的 sha256/耗时/状态）、资源采样 samples.json、oom.txt、pdflist.txt
"""
import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests
import urllib3

urllib3.disable_warnings()


def patch_dns(domain: str, ip: str = "127.0.0.1"):
    """只把验收域名解析到本机隧道（不修改系统 hosts；只影响本进程）。"""
    _orig = socket.getaddrinfo

    def _patched(host, *args, **kw):
        if host == domain:
            host = ip
        return _orig(host, *args, **kw)

    socket.getaddrinfo = _patched


class Sess:
    def __init__(self, base, ca, user, pw):
        self.base = base
        self.s = requests.Session()
        self.s.verify = ca
        self.s.get(f"{base}/api/auth/csrf/")
        tok = self.s.cookies.get("csrftoken", "")
        r = self.s.post(f"{base}/api/auth/login/", json={"username": user, "password": pw},
                        headers={"X-CSRFToken": tok, "Referer": base + "/"})
        if r.status_code != 200:
            raise RuntimeError(f"登录失败 {user}: {r.status_code} {r.text[:120]}")
        self.csrf = self.s.cookies.get("csrftoken", "")
        me = self.s.get(f"{base}/api/auth/me/").json()
        print(f"[stress] 登录 {user}（{me.get('role')}）")

    def get(self, p):
        r = self.s.get(self.base + p)
        if r.status_code != 200:
            raise RuntimeError(f"GET {p} → {r.status_code}")
        return r.json()

    def post(self, p, body=None):
        r = self.s.post(self.base + p, json=body or {}, headers={"X-CSRFToken": self.csrf})
        return r.status_code, r.json() if r.headers.get("content-type", "").startswith("application/json") else None

    def make_quote(self):
        """复用 E2E 数据：第一个项目、第一个客户、已签收主体、第一个产品；生成并冻结一份报价，返回 (rev_id, sha256)。"""
        proj = self.get("/api/projects/")[0]
        acc = self.get("/api/accounts/")[0]
        ents = [e for e in self.get("/api/legal-entities/") if e.get("signoff")]
        ent = ents[0]
        prod = self.get("/api/products/")[0]
        s, q = self.post("/api/quotations/", {"project": proj["id"], "recipient": acc["id"], "legal_entity": ent["id"]})
        if s != 201:
            raise RuntimeError(f"创建报价失败 {s}: {q}")
        rid = q["latest"]["id"]
        s, _ = self.post(f"/api/quote-revisions/{rid}/lines/", {"product": prod["id"], "qty": "2", "discount_rate": "0"})
        if s != 201:
            raise RuntimeError(f"添加明细失败 {s}")
        s, d = self.post(f"/api/quote-revisions/{rid}/render/")
        if s != 200:
            raise RuntimeError(f"生成 PDF 失败 {s}: {d}")
        r = self.s.get(f"{self.base}/api/quote-revisions/{rid}/pdf/")
        if r.status_code != 200 or not r.content.startswith(b"%PDF"):
            raise RuntimeError(f"下载 PDF 异常 {r.status_code}")
        sha = hashlib.sha256(r.content).hexdigest()
        if d and d.get("pdf_sha256") != sha:
            raise RuntimeError("PDF 哈希与接口登记不一致")
        return rid, sha


def server_sample():
    """经 SSH 采样服务器资源（免费/MemAvailable/Swap/负载/是否 OOM 记录）。"""
    cmd = ("free -m | awk 'NR==2{print $2,$3,$4,$7}'; "
           "swapon --show | awk 'NR==2{print $3,$4}'; "
           "uptime | sed 's/.*load average/load/'; "
           "sudo -n dmesg -T 2>/dev/null | grep -icE 'out of memory|killed process' ; "
           "systemctl is-active postgresql nginx; "
           "ps -eo rss,comm --sort=-rss | head -4 | awk '{print $2,$1/1024\"MB\"}'")
    try:
        out = subprocess.run(["/c/Windows/System32/OpenSSH/ssh.exe", "-o", "BatchMode=yes", "ish-cloud", cmd],
                             capture_output=True, text=True, timeout=30)
        return out.stdout.strip().replace("\n", " | ")
    except Exception as e:  # noqa: BLE001 —— 采样失败不中断压测
        return f"sample error: {e}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--domain", default="www.work.bolenteck.com")
    ap.add_argument("--ca", required=True, help="QA CA PEM")
    ap.add_argument("--assistant-pw", default="Lan-2026-pass")
    ap.add_argument("--seq", type=int, default=30, help="连续生成份数")
    ap.add_argument("--conc", type=int, default=10, help="3 人并发每人份数")
    ap.add_argument("--ssh", default="ish-cloud")
    args = ap.parse_args()
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    base = f"https://{args.domain}"
    patch_dns(args.domain)

    print("[stress] 健康检查")
    h = requests.get(f"{base}/healthz", verify=args.ca, timeout=10)
    h.raise_for_status()
    print("[stress] healthz:", h.json())

    results, samples = [], []
    t0 = time.time()
    try:
        for phase, n in (("seq", args.seq),):
            sess = Sess(base, args.ca, "assistant", args.assistant_pw)
            for i in range(n):
                t = time.time()
                rid, sha = sess.make_quote()
                results.append({"phase": "seq", "i": i, "rev": rid, "sha256": sha,
                                "ms": round((time.time() - t) * 1000), "ok": True})
                if i % 5 == 0:
                    samples.append({"t": round(time.time() - t0, 1), "phase": "seq", "s": server_sample()})
            sess.s.close()

        for phase, n in (("conc", args.conc),):
            barrier = threading.Barrier(3)
            lock = threading.Lock()

            def worker(who):
                s = Sess(base, args.ca, who, args.assistant_pw)
                barrier.wait()
                for i in range(n):
                    t = time.time()
                    try:
                        rid, sha = s.make_quote()
                        with lock:
                            results.append({"phase": "conc", "who": who, "i": i, "rev": rid, "sha256": sha,
                                            "ms": round((time.time() - t) * 1000), "ok": True})
                    except Exception as e:  # noqa: BLE001
                        with lock:
                            results.append({"phase": "conc", "who": who, "i": i, "ok": False, "err": str(e)[:200]})
                s.s.close()

            threads = []
            for who in ("assistant", "leader", "finance"):
                th = threading.Thread(target=worker, args=(who,))
                th.start(); threads.append(th)
            while any(th.is_alive() for th in threads):
                samples.append({"t": round(time.time() - t0, 1), "phase": "conc", "s": server_sample()})
                time.sleep(2)
            for th in threads:
                th.join()
    finally:
        samples.append({"t": round(time.time() - t0, 1), "phase": "end", "s": server_sample()})

    ok = [r for r in results if r["ok"]]
    ms = sorted(r["ms"] for r in ok)
    def pct(p):
        return round(ms[min(len(ms) - 1, int(len(ms) * p))]) if ms else None
    summary = {"total": len(results), "ok": len(ok), "fail": len(results) - len(ok),
               "p50_ms": pct(0.5), "p95_ms": pct(0.95), "max_ms": pct(1.0),
               "elapsed_s": round(time.time() - t0, 1),
               "oom_lines_server": server_sample()}
    (out / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "samples.json").write_text(json.dumps(samples, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    print(f"[stress] 证据目录：{out}")
    sys.exit(0 if summary["fail"] == 0 else 1)


if __name__ == "__main__":
    main()
