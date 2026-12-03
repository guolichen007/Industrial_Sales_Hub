# -*- coding: utf-8 -*-
"""R02 登录门户与会话流程浏览器验收（真实浏览器 + 真实后端 Session/CSRF）。

覆盖：
 L01 未登录访问根路径 → 企业登录门户（品牌素材加载、无业务导航）
 L02 未登录深链接（/quotes、/execution、/projects/1）→ 门户、不渲染业务页、不泄露业务 API 数据
 L03 深链接登录后原地进入目标页面（地址不丢失）
 L04 刷新保持登录（服务端 Session 恢复）
 L05 退出登录 → 回到门户并提示“已退出”；返回键/刷新不能回到业务页
 L06 会话失效（服务端删除会话）→ 下一次业务请求即回到门户并提示失效
 L07 错误口令提示、不暴露账号是否存在差异
 L08 移动视口 390×844 门户无横向溢出；桌面 1366/1920 截图
 L09 浏览器 console/page error 为零
用法：E2E_BASE=http://127.0.0.1:5173 E2E_USER=<账号> E2E_PW=<口令> python e2e_login_portal.py <输出目录>
"""
import json
import os
import sys

from playwright.sync_api import sync_playwright

BASE = os.environ["E2E_BASE"].rstrip("/")
USER, PW = os.environ["E2E_USER"], os.environ["E2E_PW"]
OUT = sys.argv[1]
os.makedirs(OUT, exist_ok=True)
results, errors = [], []


def check(name, cond, detail=""):
    results.append({"name": name, "pass": bool(cond), "detail": "" if cond else str(detail)[:300]})
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f" — {detail}"))


def track(page, tag):
    page.on("pageerror", lambda e: errors.append(f"{tag} pageerror: {e}"))
    # 预期的 HTTP 状态资源日志不算错误：未登录探测 /api/auth/me/ → 403；L07 故意错误口令 → 400 invalid_credentials
    expected = ("status of 400", "status of 401", "status of 403")
    page.on("console", lambda m: m.type == "error" and not any(s in m.text for s in expected) and errors.append(f"{tag} console: {m.text}"))


def portal_visible(p):
    return p.locator(".login.portal").count() == 1 and p.locator("aside").count() == 0


def imgs_loaded(p):
    return p.evaluate("""() => [...document.querySelectorAll('.login.portal img')].map(i => [i.getAttribute('src'), i.complete && i.naturalWidth > 0])""")


def do_login(p, user=USER, pw=PW):
    p.fill("#u", user)
    p.fill("#p", pw)
    p.click(".loginbox button.btn.primary")


with sync_playwright() as pw_:
    b = pw_.chromium.launch()

    # ---------- L01 门户 ----------
    ctx = b.new_context(viewport={"width": 1366, "height": 768}, locale="zh-CN")
    p = ctx.new_page()
    track(p, "desktop")
    p.goto(BASE + "/")
    p.wait_for_selector(".login.portal", timeout=15000)
    p.wait_for_timeout(600)
    loaded = imgs_loaded(p)
    check("L01 未登录根路径显示企业登录门户（无业务导航）", portal_visible(p))
    check("L01 品牌素材（hero/lockup/mark）全部加载", len(loaded) == 3 and all(ok for _, ok in loaded), loaded)
    check("L01 门户标题与公司名称", "企业登录" in p.inner_text(".loginbox") and "博恩特" in p.inner_text(".loginbox"))
    p.screenshot(path=f"{OUT}/L01_portal_1366.png", full_page=True)

    # ---------- L02 深链接未登录 ----------
    api_hits = []
    p.on("response", lambda r: "/api/" in r.url and "/api/auth/" not in r.url and "/api/public-info/" not in r.url and api_hits.append((r.url, r.status)))
    for path in ["/quotes", "/execution", "/projects/1", "/settings"]:
        p.goto(BASE + path)
        p.wait_for_selector(".login.portal", timeout=15000)
        p.wait_for_timeout(300)
        check(f"L02 未登录深链接 {path} → 门户且地址保留", portal_visible(p) and p.url.endswith(path), p.url)
    check("L02 未登录期间不请求任何业务 API", api_hits == [], api_hits[:5])

    # ---------- L07 错误口令 ----------
    p.goto(BASE + "/quotes")
    p.wait_for_selector(".login.portal")
    do_login(p, USER, "wrong-password-x")
    p.wait_for_selector(".loginbox .err", timeout=10000)
    msg_bad_pw = p.inner_text(".loginbox .err")
    do_login(p, "no_such_user_x", "wrong-password-x")
    p.wait_for_timeout(1200)
    msg_no_user = p.inner_text(".loginbox .err")
    check("L07 错误口令提示且仍在门户", portal_visible(p) and msg_bad_pw, msg_bad_pw)
    check("L07 账号不存在与口令错误提示一致（不暴露账号存在性）", msg_bad_pw == msg_no_user, (msg_bad_pw, msg_no_user))

    # ---------- L03 深链接登录后原地进入 ----------
    do_login(p)
    p.wait_for_selector("aside", timeout=15000)
    p.wait_for_timeout(800)
    check("L03 深链接 /quotes 登录后原地进入报价中心", p.url.endswith("/quotes") and "报价中心" in p.inner_text(".topbar"), p.url)
    check("L03 侧栏使用博恩特品牌标", p.locator("aside img.brand-mark-img").count() == 1)
    p.screenshot(path=f"{OUT}/L03_after_login_quotes.png", full_page=False)

    # ---------- L04 刷新保持登录 ----------
    p.goto(BASE + "/execution")
    p.wait_for_selector("aside", timeout=15000)
    p.reload()
    p.wait_for_selector("aside", timeout=15000)
    check("L04 刷新后仍保持登录（服务端 Session 恢复）", p.url.endswith("/execution") and not portal_visible(p), p.url)
    cookies = {c["name"]: c for c in ctx.cookies()}
    sess = cookies.get("ish_session") or cookies.get("sessionid")
    check("L04 会话 Cookie 为 HttpOnly", bool(sess) and sess["httpOnly"], sess)
    check("L04 CSRF Cookie 存在（前端写请求带 X-CSRFToken）", "csrftoken" in cookies, list(cookies))

    # ---------- L05 退出 ----------
    p.click("aside button:has-text('退出登录')")
    p.wait_for_selector(".login.portal", timeout=10000)
    check("L05 退出后回到门户并提示", portal_visible(p) and "已失效或已退出" in p.inner_text(".loginbox"))
    check("L05 退出后地址回到根路径", p.url.rstrip("/") == BASE, p.url)
    p.go_back()
    p.wait_for_timeout(800)
    check("L05 返回键不能回到业务页面", portal_visible(p) or p.locator("aside").count() == 0, p.url)
    p.reload()
    p.wait_for_selector(".login.portal", timeout=10000)
    check("L05 退出后刷新仍为门户（服务端会话已删除）", portal_visible(p))
    r = p.request.get(BASE + "/api/auth/me/")
    check("L05 退出后 /api/auth/me/ 拒绝", r.status in (401, 403), r.status)

    # ---------- L06 会话失效（服务端删除会话：清除 Cookie 模拟会话被吊销/超时）----------
    do_login(p)
    p.wait_for_selector("aside", timeout=15000)
    p.goto(BASE + "/projects")
    p.wait_for_selector("aside", timeout=15000)
    # 用另一个上下文以同账号登录后退出不会影响本会话；此处直接让本会话在服务端失效：调用 logout API（等价服务端删除）后不刷新页面
    p.evaluate("""async () => { const c = document.cookie.match(/csrftoken=([^;]+)/); await fetch('/api/auth/logout/', {method:'POST', headers:{'X-CSRFToken': c ? c[1] : ''}, credentials:'same-origin'}); }""")
    # 页面仍显示业务界面；下一次业务操作（切换页面触发 API）应立刻回到门户
    p.click("aside a.navitem >> nth=0")
    p.wait_for_selector(".login.portal", timeout=15000)
    check("L06 会话在服务端失效后，下一次业务请求即回到门户", portal_visible(p))
    check("L06 门户提示登录已失效", "已失效或已退出" in p.inner_text(".loginbox"))

    # ---------- L08 移动视口 ----------
    cm = b.new_context(viewport={"width": 390, "height": 844}, locale="zh-CN", is_mobile=True, has_touch=True)
    pm = cm.new_page()
    track(pm, "mobile")
    pm.goto(BASE + "/quotes")
    pm.wait_for_selector(".login.portal", timeout=15000)
    pm.wait_for_timeout(600)
    over = pm.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1")
    check("L08 手机 390px 门户无横向溢出", not over)
    box = pm.locator(".loginbox").bounding_box()
    check("L08 手机登录卡片完整可见", box and box["x"] >= 0 and box["x"] + box["width"] <= 391, box)
    pm.screenshot(path=f"{OUT}/L08_portal_mobile_390.png", full_page=True)
    do_login(pm)
    pm.wait_for_selector("aside", timeout=15000)
    check("L08 手机登录后进入原深链接", pm.url.endswith("/quotes"), pm.url)
    cd = b.new_context(viewport={"width": 1920, "height": 1080}, locale="zh-CN")
    pd = cd.new_page()
    track(pd, "1920")
    pd.goto(BASE + "/")
    pd.wait_for_selector(".login.portal", timeout=15000)
    pd.wait_for_timeout(600)
    pd.screenshot(path=f"{OUT}/L08_portal_1920.png", full_page=True)
    check("L08 1920 门户无横向溢出", not pd.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"))

    b.close()

check("L09 浏览器无 console/page error", not errors, errors[:5])
json.dump({"results": results, "errors": errors}, open(f"{OUT}/login_portal_results.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
n = sum(r["pass"] for r in results)
print(f"\n{n}/{len(results)} PASS")
sys.exit(0 if n == len(results) else 1)
