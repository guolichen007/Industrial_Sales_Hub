"""V2.1-LAN 浏览器验收（真实 Waitress + PostgreSQL + LAN 模式 + 真实账号，不使用演示数据）。

用法：E2E_BASE=http://<主机局域网IP>:8000 E2E_ADMIN=<管理员> E2E_ADMIN_PW=<密码> python e2e/e2e_v21_lan.py <输出目录>
流程：管理员创建 5 个业务账号 → 负责人维护出具主体 → 销售登记无客户项目并关联参与方 → 商务为两家公司/客户报价、V2 →
      财务确认合同（无金额）→ 财务更新节点 → 第二个浏览器上下文中销售在刷新/轮询后看到节点 → 负责人补录金额/业绩/案例 →
      销售生成公开案例 PDF；R02：两工作区（无询价登记）、中标转交锁定销售、两条状态线、操作记录、内部业绩 PDF；同时验证每个角色的菜单、越权 API、金额泄露、移动端、无 JS 错误；记录 API 时延 P95。
"""
import json
import os
import re
import statistics
import sys
import time

from playwright.sync_api import sync_playwright

BASE = os.environ["E2E_BASE"].rstrip("/")
ADMIN, ADMIN_PW = os.environ["E2E_ADMIN"], os.environ["E2E_ADMIN_PW"]
OUT = sys.argv[1]
os.makedirs(OUT, exist_ok=True)
PW = "Lan-2026-pass"
USERS = {"leader": ("张经理", "LEADER"), "assistant": ("商务·刘敏", "ASSISTANT"), "sales": ("销售·李工", "SALES"), "sales2": ("销售·王工", "SALES"), "finance": ("财务·陈静", "FINANCE")}
results, js_errors, timings = [], [], []


def check(name, cond, detail=""):
    results.append({"name": name, "pass": bool(cond), "detail": "" if cond else str(detail)[:300]})
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f" — {detail}"))


def track(page, who):
    page.on("pageerror", lambda e: js_errors.append(f"{who}: {e}"))
    page.on("console", lambda m: m.type == "error" and "403" not in m.text and "404" not in m.text and "409" not in m.text and "400" not in m.text and js_errors.append(f"{who}: {m.text}"))
    def done(req):
        if not req.url.startswith(BASE + "/api/"):
            return
        t = req.timing  # requestfinished 时 responseEnd 已可用（相对 startTime 的毫秒）
        resp = req.response()
        timings.append((req.method, re.sub(r"/\d+/", "/{id}/", req.url[len(BASE):].split("?")[0]), t["responseEnd"], resp.status if resp else 0, who))

    page.on("requestfinished", done)
    page.on("response", lambda r: r.url.startswith(BASE + "/api/") and r.status >= 500 and timings.append((r.request.method, r.url[len(BASE):], -1, r.status, who)))


def login(ctx, user, pw):
    p = ctx.new_page()
    track(p, user)
    p.goto(BASE + "/")
    p.fill("#u", user)
    p.fill("#p", pw)
    p.click("button.btn.primary")
    try:
        p.wait_for_selector("aside", timeout=15000)
    except Exception:
        # 失败证据：截图 + 页面文本，CI 制品中可直接查看
        tag = f"login_fail_{user}_{p.viewport_size['width'] if p.viewport_size else 0}"
        p.screenshot(path=f"{OUT}/{tag}.png", full_page=True)
        open(f"{OUT}/{tag}.txt", "w", encoding="utf-8").write(p.inner_text("body"))
        raise
    return p


def api(page, method, path, body=None):
    """在页面上下文里发请求（带 Session 与 CSRF），返回 (status, json)。"""
    js = """async ([m, p, b]) => {
      const c = document.cookie.match(/csrftoken=([^;]+)/);
      const r = await fetch('/api' + p, {method: m, headers: {'Content-Type': 'application/json', 'X-CSRFToken': c ? c[1] : ''}, body: b ? JSON.stringify(b) : undefined, credentials: 'same-origin'});
      let d = null; try { d = await r.json(); } catch (e) {}
      return [r.status, d];
    }"""
    return page.evaluate(js, [method, path, body])


def nav_labels(p):
    return " ".join(p.locator(".nav a").all_inner_texts())


with sync_playwright() as pw:
    b = pw.chromium.launch()
    new = lambda w=1366, h=768: b.new_context(viewport={"width": w, "height": h}, locale="zh-CN")

    # ---------- 管理员：创建业务账号 ----------
    ca = new()
    pa = login(ca, ADMIN, ADMIN_PW)
    pa.wait_for_selector("text=系统管理")
    pa.screenshot(path=f"{OUT}/01_admin_home_1366.png", full_page=True)
    check("管理员首页为系统管理（无业务金额）", "运行模式" in pa.inner_text("body") and "报价中心" not in nav_labels(pa))
    for u, (name, role) in USERS.items():
        s, d = api(pa, "POST", "/users/", {"username": u, "display_name": name, "role": role, "password": PW})
        check(f"管理员创建账号 {u}", s == 201, d)
    s, _ = api(pa, "GET", "/quotations/")
    check("管理员访问报价 API 被拒", s == 403, s)
    s, d = api(pa, "PATCH", f"/users/{api(pa, 'GET', '/auth/me/')[1]['id']}/", {"role": "SALES"})
    check("最后一个管理员不能自降级", s == 409, d)
    pa.goto(BASE + "/settings")
    pa.wait_for_selector("text=账号与角色")
    pa.screenshot(path=f"{OUT}/02_admin_users.png", full_page=True)

    # ---------- 负责人：验证直接 PATCH 主体受保护字段被 409 拦截，首次安装后三家模板均未签收 ----------
    cl = new()
    pl = login(cl, "leader", PW)
    ents = api(pl, "GET", "/legal-entities/")[1]
    s_direct, d_direct = api(pl, "PATCH", f"/legal-entities/{ents[0]['id']}/", {"address": "直接修改应被拒绝"})
    check("R03.2 禁止直接 PATCH 主体签收受保护字段（409 change_request_required）", s_direct == 409 and (d_direct or {}).get("code") == "change_request_required", (s_direct, d_direct))
    # RC2：首次安装后模板未签收 → 只能生成试用报价；签收仅负责人，按模板版本记录
    check("首次安装后三家模板均未签收", all(e.get("signoff") is None for e in api(pl, "GET", "/legal-entities/")[1]))
    for n in ["北方重工设备有限公司", "南方港机制造股份有限公司", "华东港口产业集团"]:
        api(pl, "POST", "/accounts/", {"name": n, "kinds": ["主机厂"] if "港口" not in n else ["业主"]})
    check("负责人首页", "经营与项目总览" in pl.inner_text("body"))
    pl.screenshot(path=f"{OUT}/03_leader_home_1920.png", full_page=True)

    # ---------- 销售：无客户建项目、关联参与方 ----------
    cs = new()
    ps = login(cs, "sales", PW)
    labels = nav_labels(ps)
    check("销售菜单无报价中心/产品库", "报价中心" not in labels and "产品型号库" not in labels, labels)
    ps.goto(BASE + "/projects?new=1")
    ps.wait_for_selector(".modal")
    ps.fill(".modal input.input >> nth=0", "LAN验收·滨海码头改造")
    ps.click(".modalfoot button.primary")
    ps.wait_for_url("**/projects/*")
    ps.wait_for_selector(".detailbanner")
    pid = int(ps.url.rstrip("/").split("/")[-1])
    check("销售登记无客户项目", "尚未关联客户" in ps.inner_text("body"))
    for idx, role in [(0, "主机厂"), (1, "主机厂"), (2, "业主")]:
        ps.locator("button:has-text('关联参与方')").first.click()
        ps.wait_for_selector(".modal select")
        ps.wait_for_timeout(400)
        ps.locator(".modal select").first.select_option(index=idx)
        ps.locator(".modal select").nth(1).select_option(role)
        ps.click(".modalfoot button.primary")
        ps.wait_for_timeout(700)
    check("项目关联 3 个参与方", ps.locator(".card:has-text('参与方') table tbody tr").count() == 3)
    s, _ = api(ps, "PATCH", f"/projects/{pid}/", {"presale_phase": "成交"})
    check("销售不能直接设为成交", s == 400, s)
    ps.screenshot(path=f"{OUT}/04_sales_project.png", full_page=True)

    # ---------- 商务：两家公司/客户报价 + V2 ----------
    cas = new(1920, 1080)
    pas = login(cas, "assistant", PW)
    api(pas, "POST", "/product-categories/", {"name": "润滑系统"})
    cat = api(pas, "GET", "/product-categories/")[1][0]["id"]
    s, prod = api(pas, "POST", "/products/", {"sku": "LUB-320", "model": "LUB-320", "name": "集中润滑系统", "category": cat, "unit": "套", "base_price": "39000", "params": [{"label": "工作压力", "value": "25", "unit": "MPa"}, {"label": "储油量", "value": "320", "unit": "L"}]})
    check("商务新增产品", s == 201, prod)
    accs = api(pas, "GET", "/accounts/")[1]
    acc = {a["name"]: a["id"] for a in accs}
    qids = []
    for ent, rec in [(ents[0]["id"], acc["北方重工设备有限公司"]), (ents[1]["id"], acc["南方港机制造股份有限公司"])]:
        s, q = api(pas, "POST", "/quotations/", {"project": pid, "recipient": rec, "legal_entity": ent})
        qids.append(q["id"])
        rid = q["latest"]["id"]
        api(pas, "POST", f"/quote-revisions/{rid}/lines/", {"product": prod["id"], "qty": "2"})
    # 未签收：正式生成被拒（409 template_unsigned），试用生成带水印且不能标记“已发送”
    rid_trial = api(pas, "GET", f"/quotations/{qids[1]}/")[1]["latest"]["id"]
    s, d = api(pas, "POST", f"/quote-revisions/{rid_trial}/render/")
    check("模板未签收时正式生成被拒（409）", s == 409 and d.get("code") == "template_unsigned", (s, d))
    s, d = api(pas, "POST", f"/quote-revisions/{rid_trial}/render/", {"trial": True})
    check("未签收可生成试用报价（is_trial）", s == 200 and d.get("is_trial") is True, (s, d))
    s, d = api(pas, "POST", f"/quotations/{qids[1]}/status/", {"status": "SENT"})
    check("试用报价不能标记已发送（409）", s == 409 and d.get("code") == "trial_quote", (s, d))
    def direct_signoff(pg, ent_id, note, contract=False):
        prev_ep = "contract-signoff-preview" if contract else "signoff-preview"
        conf_ep = "contract-signoff-preview-confirm" if contract else "signoff-preview-confirm"
        sign_ep = "signoff-contract" if contract else "signoff"
        checklist = (
            [
                "合同主体信息（卖方名称、税号、开户行/账号）",
                "产品明细与含税总额、大写金额",
                "交货与验收条款、付款与质保金条款",
                "违约责任、争议解决及其他约定",
                "双方签字盖章栏与页脚版本信息",
            ]
            if contract
            else [
                "公司抬头（中英文名称、地址、联系方式）",
                "Logo 显示位置与清晰度",
                "税率与含税/未税金额计算及大写",
                "默认商务条款与页脚说明",
                "多行分页效果与页码显示",
            ]
        )
        csrf = pg.evaluate("() => (document.cookie.match(/csrftoken=([^;]+)/)||[])[1]||''")
        rp = pg.request.post(f"{BASE}/api/legal-entities/{ent_id}/{prev_ep}/", headers={"Content-Type": "application/json", "X-CSRFToken": csrf}, data="{}")
        sha = rp.headers.get("x-preview-pdf-sha256", "")
        if rp.status == 200 and sha:
            api(pg, "POST", f"/legal-entities/{ent_id}/{conf_ep}/", {"preview_pdf_sha256": sha})
        return api(pg, "POST", f"/legal-entities/{ent_id}/{sign_ep}/", {"note": note, "preview_pdf_sha256": sha, "checklist": checklist})

    s, _ = api(pas, "POST", f"/legal-entities/{ents[0]['id']}/signoff/", {"note": "E2E：商务尝试签收"})
    check("商务不能签收模板（403）", s == 403, s)
    s, d = direct_signoff(pl, ents[0]["id"], "E2E：负责人已核对公司抬头、Logo、金额与条款样张后签收 A")
    check("负责人签收模板 A（记录版本/责任人）", s == 201 and d["signoff"]["signed_by"] == "张经理" and d["signoff"]["template_version"], (s, d))
    pas.goto(f"{BASE}/quotes/{qids[0]}")
    pas.wait_for_selector("text=报价明细")
    first = pas.locator(".linebox").first
    price = first.locator(".lineedit input").nth(3)
    price.fill("37500")
    price.press("Enter")
    pas.wait_for_timeout(900)
    total = pas.locator(".totals b").nth(2).inner_text()
    check("报价改价后后端重算（R02 含税终价 2×37,500=75,000）", "75,000.00" in total, total)
    pas.on("dialog", lambda d: d.accept())
    pas.click("text=生成正式 PDF 并冻结")
    pas.wait_for_selector("text=下载 PDF", timeout=30000)
    check("报价 V1 冻结", pas.locator(".linebox .lineedit input").first.is_disabled())
    pas.screenshot(path=f"{OUT}/05_assistant_quote_frozen_1920.png", full_page=True)
    q1 = api(pas, "GET", f"/quotations/{qids[0]}/")[1]
    v1 = q1["revisions"][0]
    r = pas.request.get(f"{BASE}/api/quote-revisions/{v1['id']}/pdf/")
    import hashlib

    check("V1 PDF 下载哈希与存档一致", r.status == 200 and hashlib.sha256(r.body()).hexdigest() == v1["pdf_sha256"])
    pas.click("text=+ 新版本")
    try:
        pas.wait_for_selector("button:has-text('V2')", timeout=15000)
    except Exception:  # noqa: BLE001 —— 由下方断言记录失败
        pass
    check("创建 V2 草稿", pas.locator("button:has-text('V2')").count() == 1)
    r2 = pas.request.get(f"{BASE}/api/quote-revisions/{v1['id']}/pdf/")
    check("V2 创建后 V1 原字节不变", hashlib.sha256(r2.body()).hexdigest() == v1["pdf_sha256"])
    # 第二份报价：V1 是试用版本；负责人签收模板 B 后新建 V2，先明确确认单价再生成正式版本
    s, _ = direct_signoff(pl, ents[1]["id"], "E2E：负责人已核对公司抬头、Logo、金额与条款样张后签收 B")
    s, nv = api(pas, "POST", f"/quotations/{qids[1]}/revisions/")
    ln_id = nv["lines"][0]["id"]
    s_p, _ = api(pas, "PATCH", f"/quote-revisions/{nv['id']}/lines/{ln_id}/", {"unit_price": "39000", "price_confirmed": True, "expected_version": nv["lock_version"]})
    check("第二家公司/客户：正式生成前明确确认单价", s_p == 200, s_p)
    s, d = api(pas, "POST", f"/quote-revisions/{nv['id']}/render/")
    check("第二家公司/客户：签收后新版本生成正式报价", s == 200 and d.get("is_trial") is False, (s, d))
    s, _ = api(pas, "POST", f"/quotations/{qids[1]}/status/", {"status": "SENT"})
    check("正式版本可标记已发送", s == 200, s)

    # ---------- 销售越权反例 ----------
    for path in [f"/quotations/{qids[0]}/", f"/quote-revisions/{v1['id']}/", f"/projects/{pid}/finance/"]:
        s, _ = api(ps, "GET", path)
        check(f"销售访问 {path} 被拒", s in (403, 404), s)
    s, rel = api(ps, "GET", f"/projects/{pid}/related/")
    check("销售项目关联无报价、无订单", rel["quotes"] == [] and rel["orders"] == [])
    s, lst = api(ps, "GET", "/projects/")
    check("销售项目列表无报价数量字段", "quote_count" not in json.dumps(lst))
    r = ps.request.get(f"{BASE}/api/quote-revisions/{v1['id']}/pdf/")
    check("销售直接下载报价 PDF 被拒", r.status == 403, r.status)

    # ---------- R02-01（替代 RC3-G0 询价步骤）：询价登记已移除、报价中心为商务首入口；中标转交锁定销售、两条状态线 ----------
    check("RC3 销售看到“销售工作区”", "销售工作区" in ps.inner_text("aside"), ps.inner_text("aside")[:120])
    check("R02 商务工作区无询价登记、有报价中心", "商务工作区" in pas.inner_text("aside") and "询价登记" not in nav_labels(pas) and "报价中心" in nav_labels(pas), nav_labels(pas))
    cfi = new()
    pfi = login(cfi, "finance", PW)
    check("R02 财务在商务工作区：无询价登记、有报价中心（D-2）", "询价登记" not in nav_labels(pfi) and "报价中心" in nav_labels(pfi), nav_labels(pfi))
    s, d = api(pfi, "POST", "/inquiries/", {"project": pid, "received_on": time.strftime("%Y-%m-%d")})
    check("R02-01 旧 /inquiries 创建入口 404", s == 404, s)
    s, d = api(pfi, "GET", "/inquiries/")
    check("R02-01 旧 /inquiries 列表 404（任何角色）", s == 404, s)
    s, d = api(pas, "POST", "/quotations/", {"project": pid, "recipient": acc["华东港口产业集团"], "legal_entity": ents[0]["id"], "inquiry": 1})
    check("R02-01 报价提交 inquiry 参数被明确拒绝（400）", s == 400, (s, d))
    s, qi = api(pfi, "POST", "/quotations/", {"project": pid, "recipient": acc["华东港口产业集团"], "legal_entity": ents[0]["id"], "request_id": "e2e-fin-quote-1"})
    check("R02 财务直接新建报价（无询价、带幂等标识）", s == 201 and "inquiry" not in qi, (s, qi))
    pfi.goto(BASE + "/inquiries")
    pfi.wait_for_selector("text=报价中心", timeout=15000)
    check("R02-01 旧 /inquiries 页面跳转报价中心", "报价中心" in pfi.inner_text("body"))
    # 中标确认（早于合同）：商务在项目页点击按钮 → 销售写入锁定
    pas.goto(f"{BASE}/projects/{pid}")
    pas.wait_for_selector(".detailbanner")
    pas.click("button:has-text('中标确认 · 转交商务')")
    pas.wait_for_selector("text=已转交商务", timeout=15000)
    check("RC3 商务中标确认后显示“已中标 · 已转交商务”", "已转交商务" in pas.inner_text(".detailbanner"))
    ps.goto(f"{BASE}/projects/{pid}")
    ps.wait_for_selector(".detailbanner")
    ps.wait_for_selector("text=销售只读")
    check("RC3 负责销售页面只读：无编辑/跟进/参与方按钮", ps.locator("button:has-text('编辑项目')").count() == 0 and ps.locator("button:has-text('+ 售前跟进')").count() == 0
          and ps.locator("button:has-text('关联参与方')").count() == 0)
    s1, _ = api(ps, "PATCH", f"/projects/{pid}/", {"description": "中标后改"})
    s2, _ = api(ps, "POST", f"/projects/{pid}/updates/", {"stream": "PRESALE", "title": "中标后跟进"})
    s3, _ = api(ps, "POST", f"/projects/{pid}/parties/", {"account": acc["华东港口产业集团"], "party_role": "业主"})
    s4, _ = api(ps, "GET", f"/projects/{pid}/")
    check("RC3 锁定后销售写接口 403、读取 200", (s1, s2, s3, s4) == (403, 403, 403, 200), (s1, s2, s3, s4))
    s, d = api(pas, "POST", f"/projects/{pid}/tracks/", {"track": "DELIVERY", "code": "IN_PRODUCTION", "public_note": "已排产", "private_note": "内部：成本超预算 8 万"})
    check("RC3 商务记录生产交付状态", s == 201, (s, d))
    s, d = api(pas, "POST", f"/projects/{pid}/tracks/", {"track": "PAYMENT", "code": "PREPAID"})
    check("RC3 商务不能写资金状态（403）", s == 403, s)
    s, d = api(pfi, "POST", f"/projects/{pid}/tracks/", {"track": "PAYMENT", "code": "PREPAID", "public_note": "预付款已到账", "private_note": "到账 36 万"})
    check("RC3 财务记录资金状态，两条线互不覆盖", s == 201 and d["summary"]["delivery"]["code"] == "IN_PRODUCTION" and d["summary"]["payment"]["code"] == "PREPAID", (s, d))
    ps.reload()
    ps.wait_for_selector("text=交付与资金状态")
    ps.wait_for_selector("text=预付款已到账")
    body = ps.inner_text("body")
    check("RC3 销售看到交付/资金安全摘要且无金额与内部说明", "生产中" in body and "预付款已到账" in body and "36 万" not in body and "8 万" not in body and "内部：" not in body, body[:300])
    s, raw = api(ps, "GET", f"/projects/{pid}/tracks/")
    check("RC3 销售状态接口无 private_note", "private_note" not in json.dumps(raw, ensure_ascii=False) and "36 万" not in json.dumps(raw, ensure_ascii=False))
    ps.screenshot(path=f"{OUT}/12_rc3_sales_locked_tracks.png", full_page=True)
    ps.click(".tabbar >> text=操作记录")
    ps.wait_for_selector("text=中标确认/转交商务")
    act = ps.inner_text("body")
    check("RC3 销售操作记录：有动作/操作人，无内部摘要", "记录交付/资金状态" in act and "36 万" not in act and "字段：" not in act, act[:300])
    pas.reload()
    pas.wait_for_selector("text=交付与资金状态")
    check("RC3 商务可见内部说明", "成本超预算 8 万" in pas.inner_text("body"))
    pas.screenshot(path=f"{OUT}/13_rc3_assistant_tracks.png", full_page=True)

    # ---------- RC3 审查 R76-P1-01：中标已转交、尚无合同、已有交付/资金状态的项目，另一位销售在默认入口能找到 ----------
    s76, p76 = api(ps, "POST", "/projects/", {"name": "R76·中标未签约项目"})
    api(pas, "POST", f"/projects/{p76['id']}/handoff/", {})
    api(pas, "POST", f"/projects/{p76['id']}/tracks/", {"track": "DELIVERY", "code": "IN_PRODUCTION", "private_note": "内部：成本 9 万"})
    api(pfi, "POST", f"/projects/{p76['id']}/tracks/", {"track": "PAYMENT", "code": "PREPAID", "private_note": "到账 18 万"})
    c76 = new()
    p76s = login(c76, "sales2", PW)
    p76s.goto(BASE + "/")
    p76s.wait_for_selector("text=全团队中标跟踪项目")
    p76s.wait_for_selector("text=R76·中标未签约项目", timeout=15000)
    home = p76s.inner_text("body")
    check("RC3 R76 另一位销售首页“中标跟踪”表能找到未签约项目并显示生产中/预付款已到账", "R76·中标未签约项目" in home and "生产中" in home and "预付款已到账" in home)
    check("RC3 R76 首页不泄露内部说明金额", "9 万" not in home and "18 万" not in home)
    p76s.screenshot(path=f"{OUT}/15_rc3_sales2_home_tracking.png", full_page=True)
    p76s.goto(BASE + "/execution")
    p76s.wait_for_selector("text=R76·中标未签约项目", timeout=15000)
    check("RC3 R76 项目进度页默认（中标跟踪中）能找到该项目", "R76·中标未签约项目" in p76s.inner_text("body"))
    p76s.wait_for_timeout(2500)  # 等待卡片可能的详情加载
    card76 = p76s.locator(".card:has-text('R76·中标未签约项目')").first.inner_text()
    check("RC3 R77-P2-02 进度页卡片加载后仍显示记录人与发生日期", "商务·刘敏" in card76 and "财务·陈静" in card76 and re.search(r"\d{4}-\d{2}-\d{2}", card76) is not None, card76[:200])
    # R77-P1-01：洛杉矶时区的浏览器与北京时区显示同一业务日期与记录时间
    cla = b.new_context(viewport={"width": 1366, "height": 900}, locale="zh-CN", timezone_id="America/Los_Angeles")
    pla = login(cla, "sales2", PW)
    pla.goto(f"{BASE}/projects/{p76['id']}")
    pla.wait_for_selector("text=交付与资金状态（项目总体）")
    p76s.goto(f"{BASE}/projects/{p76['id']}")
    p76s.wait_for_selector("text=交付与资金状态（项目总体）")
    grab = lambda pg: pg.locator(".card:has-text('交付与资金状态（项目总体）')").first.inner_text()
    check("RC3 R77-P1-01 洛杉矶时区与北京时区浏览器显示相同的发生日期与记录时间", grab(pla) == grab(p76s), (grab(pla)[:160], grab(p76s)[:160]))
    cla.close()
    s_tr, rows = api(p76s, "GET", "/projects/?tracking=1")
    row = [x for x in rows if x["id"] == p76["id"]]
    check("RC3 R76 列表 API tracking=1 返回安全摘要（无内部说明/金额）", s_tr == 200 and row and row[0]["status"]["delivery"]["label"] == "生产中" and "private_note" not in json.dumps(rows), s_tr)
    d_in = p76s.evaluate("() => new Date().toISOString()")
    pas.goto(BASE + "/quotes")
    pas.wait_for_selector("button:has-text('+ 新建报价')", timeout=15000)
    pas.click("button:has-text('+ 新建报价')")
    pas.wait_for_url(re.compile(r"/quotes/new/template"), timeout=10000)
    pas.wait_for_selector("[data-template-card='A']", timeout=10000)
    pas.screenshot(path=f"{OUT}/18_r10_company_template_select.png", full_page=True)
    check(
        "R10 独立公司模板选择页展示三家公司版式卡片且不自动选中第一家",
        pas.locator("[data-template-card]").count() == 3 and "已选公司版式模板" not in pas.inner_text("body"),
    )
    pas.click("[data-template-card='A'] button:has-text('使用此模板')")
    pas.wait_for_selector("text=已选公司版式模板", timeout=10000)
    pas.click("button:has-text('空白报价')")
    pas.screenshot(path=f"{OUT}/19_r10_source_and_customer.png", full_page=True)
    check(
        "R10 选定公司后清晰区分业务内容来源（常用/历史/空白）且含服务端搜索框（SearchSelect）",
        pas.locator("button:has-text('常用业务模板')").count() >= 1
        and pas.locator("button:has-text('空白报价')").count() >= 1
        and pas.locator(".searchselect input").count() >= 1,
    )
    pas.click("a:has-text('取消')")
    pas.wait_for_url(re.compile(r"/quotes$"), timeout=10000)
    s, qi2 = api(pas, "POST", "/quotations/", {"project": pid, "recipient": acc["华东港口产业集团"], "legal_entity": ents[0]["id"]})
    import datetime as _dt
    want = (_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(hours=8)).date().isoformat()
    check("R02 R76-P1-02 报价日期默认为北京时间今天", s == 201 and qi2["latest"]["quote_date"] == want, (qi2.get("latest"), want))
    pas.keyboard.press("Escape")
    pas.goto(BASE + "/")

    # ---------- 财务：确认合同（无金额）、更新节点 ----------
    cf = new()
    pf = login(cf, "finance", PW)
    check("RC3 D-2 财务菜单有报价中心", "报价中心" in nav_labels(pf))
    s, d = api(pf, "GET", "/quote-lines/history/")
    check("RC3 D-2 财务可查历史价格", s == 200, s)
    try:
        pf.wait_for_selector("text=合同确认与交付执行", timeout=15000)
    except Exception:  # noqa: BLE001 —— 由下方断言记录失败
        pass
    check("财务首页：合同确认与交付执行", "合同确认与交付执行" in pf.inner_text("body"))
    s, d = api(pf, "POST", "/order-confirmations/", {"project": pid, "legal_entity": ents[0]["id"], "basis": "CONTRACT", "order_ref": "HT-LAN-001", "contract_amount": "1"})
    check("财务提交金额被拒", s == 403, s)
    pf.goto(f"{BASE}/projects/{pid}")
    pf.wait_for_selector(".detailbanner")
    pf.click("text=登记合同/订单")
    pf.wait_for_selector(".modal")
    check("财务合同表单无金额输入", "由负责人或商务录入" in pf.inner_text(".modal"))
    # R03 弹窗字段：按字段标签精确定位“合同/订单号”输入框
    pf.locator(".modal .formfield:has-text('合同/订单号') input.input").first.fill("HT-LAN-001")
    sel_ent = pf.locator(".modal select").filter(has_text="请选择")
    if sel_ent.count():
        sel_ent.first.select_option(index=1)
    pf.click(".modalfoot >> text=登记并确认业绩")
    pf.wait_for_timeout(1500)
    body = pf.inner_text("body")
    check("财务确认后项目进入执行并自动建节点", "执行：执行中" in body and "订单已确认" in body, body[:200])
    s, orders = api(pf, "GET", "/order-confirmations/")
    check("财务订单接口无合同金额（D-2：报价权限不含合同金额）", "contract_amount" not in json.dumps(orders))
    pf.click(".tabbar >> text=合同执行")
    pf.wait_for_selector("text=执行节点")
    pf.locator("table tr:has-text('生产/备货') button:has-text('更新')").click()
    pf.locator("table tr:has-text('生产/备货') select").select_option("DELAYED")
    pf.wait_for_timeout(300)
    save_btn = pf.locator("table tr:has-text('生产/备货') button:has-text('保存')")
    check("延期未填原因时保存按钮禁用", save_btn.is_disabled())
    pf.locator("table tr:has-text('生产/备货') input[placeholder^='延期原因']").fill("主机厂图纸变更")
    save_btn.click()
    pf.wait_for_timeout(1000)
    t_update = time.time()
    pf.screenshot(path=f"{OUT}/06_finance_execution.png", full_page=True)

    # ---------- 第二个独立浏览器上下文：销售在刷新/轮询后看到更新 ----------
    cs2 = new()
    ps2 = login(cs2, "sales", PW)
    ps2.goto(f"{BASE}/execution")
    seen = False
    for _ in range(40):
        if "主机厂图纸变更" in ps2.inner_text("body") or "延期" in ps2.inner_text("body"):
            seen = True
            break
        ps2.wait_for_timeout(1000)
    lag = round(time.time() - t_update, 1)
    if not seen:
        ps2.goto(f"{BASE}/projects/{pid}")
        ps2.wait_for_selector(".detailbanner")
        ps2.click(".tabbar >> text=合同执行")
        ps2.wait_for_timeout(1000)
        seen = "主机厂图纸变更" in ps2.inner_text("body")
    check(f"另一浏览器上下文中销售看到财务更新（{lag}s 内）", seen)
    body = ps2.inner_text("body")
    check("销售执行视图无金额", "¥" not in body and "HT-LAN-001" not in body)
    ps2.screenshot(path=f"{OUT}/07_sales_sees_progress.png", full_page=True)

    # ---------- 负责人：补录金额、业绩可公开、案例 ----------
    s, perfs = api(pl, "GET", "/performances/")
    check("订单生成唯一业绩", s == 200 and len(perfs) == 1, perfs)
    s, _ = api(pl, "PATCH", f"/performances/{perfs[0]['id']}/", {"publishable": True, "public_summary": "为沿海码头斗轮机配套集中润滑系统。"})
    check("负责人设置业绩可公开", s == 200)
    pl.goto(BASE + "/performance")
    pl.wait_for_selector("table")
    pl.screenshot(path=f"{OUT}/08_leader_performance.png", full_page=True)

    # ---------- 销售：可公开案例生成 PDF ----------
    ps.goto(BASE + "/cases")
    ps.wait_for_selector(".casecheck")
    ps.locator(".casecheck").first.check()
    ps.wait_for_timeout(800)
    prev = ps.inner_text(".casepreview")
    check("案例预览无金额/合同号/主机厂", "¥" not in prev and "HT-LAN" not in prev and "北方重工" not in prev, prev)
    gen = ps.locator("button:has-text('生成案例册 PDF')")
    check("未人工确认前不能生成", gen.is_disabled())
    ps.locator("text=我已人工核对上方预览").click()
    with ps.expect_popup() as pop:
        gen.click()
    pop.value.close()  # 无头浏览器中 PDF 弹窗不会触发 load 事件；下面直接校验文件字节
    ps.wait_for_timeout(800)
    s, rels = api(ps, "GET", "/case-releases/")
    check("销售生成案例册 PDF", s == 200 and len(rels) == 1)
    r = ps.request.get(f"{BASE}/api/case-releases/{rels[0]['id']}/pdf/")
    check("案例 PDF 字节不含合同号/主机厂", r.status == 200 and b"HT-LAN" not in r.body())
    ps.screenshot(path=f"{OUT}/09_sales_cases.png", full_page=True)

    # ---------- D7：销售2 可见项目但不可编辑 ----------
    c3 = new()
    p3 = login(c3, "sales2", PW)
    p3.goto(f"{BASE}/projects/{pid}")
    p3.wait_for_selector(".detailbanner")
    check("其他销售可看项目公共进度、显示只读", "只读" in p3.inner_text(".detailbanner") and p3.locator("text=编辑项目").count() == 0)
    s, _ = api(p3, "PATCH", f"/projects/{pid}/", {"name": "篡改"})
    check("其他销售修改项目被拒", s == 403, s)
    s, perf2 = api(p3, "GET", "/performances/")
    check("其他销售看不到该业绩", perf2 == [])

    # ---------- RC2-R3：附件分型（真实浏览器上传 + 两个独立账号） ----------
    def upload(page, owner_type, owner_id, name, klass=None):
        js = """async ([ot, oid, name, klass]) => {
          const c = document.cookie.match(/csrftoken=([^;]+)/);
          const fd = new FormData(); fd.append('owner_type', ot); fd.append('owner_id', String(oid));
          if (klass) fd.append('klass', klass);
          const png = new Uint8Array([0x89,0x50,0x4E,0x47,0,0,0,0]);
          fd.append('file', new File([png], name, {type: 'image/png'}));
          const r = await fetch('/api/attachments/', {method: 'POST', body: fd, headers: {'X-CSRFToken': c ? c[1] : ''}, credentials: 'same-origin'});
          let d = null; try { d = await r.json(); } catch (e) {}
          return [r.status, d];
        }"""
        return page.evaluate(js, [owner_type, owner_id, name, klass])
    s, internal = upload(pas, "project", pid, "内部比价.png")
    s2, delivery = upload(pas, "project", pid, "发货通知.png", "DELIVERY")
    check("商务上传内部附件与交付附件", s == 201 and s2 == 201 and internal["klass"] == "INTERNAL" and delivery["klass"] == "DELIVERY", (s, s2))
    s, lst = api(p3, "GET", f"/attachments/?owner_type=project&owner_id={pid}")
    check("未授权前：其他销售看不到任何项目附件", s == 200 and lst == [], (s, lst))
    s, _ = api(p3, "PATCH", f"/attachments/{delivery['id']}/", {"sales_visible": True})
    check("销售不能自行授权“销售可见”", s == 403, s)
    s, d = api(pas, "PATCH", f"/attachments/{internal['id']}/", {"sales_visible": True})
    check("内部附件不能授权给销售（409）", s == 409, s)
    s, _ = api(pas, "PATCH", f"/attachments/{delivery['id']}/", {"sales_visible": True})
    s, lst = api(p3, "GET", f"/attachments/?owner_type=project&owner_id={pid}")
    r_ok = p3.request.get(f"{BASE}/api/attachments/{delivery['id']}/download/")
    r_no = p3.request.get(f"{BASE}/api/attachments/{internal['id']}/download/")
    check("授权后：其他销售只看到并可下载交付附件，内部附件直链 403", [x["id"] for x in lst] == [delivery["id"]] and r_ok.status == 200 and r_no.status == 403, (lst, r_ok.status, r_no.status))
    p3.goto(f"{BASE}/projects/{pid}")
    p3.wait_for_selector(".detailbanner")
    p3.click(".tabbar >> text=交付文件")
    p3.wait_for_selector("text=发货通知.png")
    check("销售页面“交付文件”页签显示授权文件且无内部文件", "内部比价" not in p3.inner_text("body"))
    s, qa = upload(pas, "quote", qids[0], "技术方案.png")
    s2, _ = api(p3, "GET", f"/attachments/?owner_type=quote&owner_id={qids[0]}")
    s3, _ = api(pf, "GET", f"/attachments/?owner_type=quote&owner_id={qids[0]}")
    check("报价附件：商务可上传，销售 403，财务可读（D-2 跟随报价权限）", s == 201 and s2 == 403 and s3 == 200, (s, s2, s3))
    s4, _ = api(pf, "GET", f"/attachments/?owner_type=order&owner_id={orders[0]['id']}")
    check("合同证据附件：财务仍 403（跟随合同金额权限）", s4 == 403, s4)
    # 历史价格（商务页面）+ 销售 403
    pas.goto(f"{BASE}/quotes")
    pas.click("text=历史价格查询")
    pas.wait_for_selector("text=LUB-320")
    s, _ = api(ps, "GET", "/quote-lines/history/")
    check("历史价格查询：商务可见、销售 403", s == 403, s)
    # 业绩导出：负责人含金额列，销售不含
    rl = pl.request.get(f"{BASE}/api/performances/export/")
    rs = ps.request.get(f"{BASE}/api/performances/export/")
    import io as _io

    from openpyxl import load_workbook as _lw

    hl = [c.value for c in next(_lw(_io.BytesIO(rl.body())).active.iter_rows())]
    hs = [c.value for c in next(_lw(_io.BytesIO(rs.body())).active.iter_rows())]
    check("业绩 Excel 导出：负责人含内部金额列，销售不含", rl.status == 200 and rs.status == 200 and "内部金额" in hl and "内部金额" not in hs, (hl, hs))

    # ---------- RC3-G3：业绩筛选 → 内部安全版 PDF ----------
    ps.goto(BASE + "/performance")
    ps.wait_for_selector("text=导出内部 PDF")
    rp = ps.request.get(f"{BASE}/api/performances/export-pdf/")
    check("RC3 销售导出内部 PDF（application/pdf，带内容哈希）", rp.status == 200 and rp.headers.get("content-type") == "application/pdf" and len(rp.headers.get("x-content-sha256", "")) == 64, rp.status)
    check("RC3 内部 PDF 字节不含合同号", b"HT-LAN" not in rp.body())
    check("RC3 D-6 页面默认导出状态为“仅已确认”", ps.locator("select:has(option[value='ALL'])").input_value() == "CONFIRMED")
    rbad = ps.request.get(f"{BASE}/api/performances/export-pdf/?export_status=EVERYTHING")
    check("RC3 D-6 非法 export_status 被拒（400）", rbad.status == 400, rbad.status)
    s, rels2 = api(ps, "GET", "/case-releases/")
    check("RC3 内部 PDF 不产生对外案例记录", len(rels2) == 1, rels2)
    s, _ = api(p3, "GET", f"/performances/export-pdf/?ids={perfs[0]['id']}")
    check("RC3 其他销售不能按 ID 指定业绩（400）", s == 400, s)
    # RC3 D-5：第二张合同后，项目页提示“项目总体状态”，完结须确认覆盖全部合同
    s, o2 = api(pl, "POST", "/order-confirmations/", {"project": pid, "legal_entity": ents[0]["id"], "basis": "CONTRACT", "order_ref": "HT-LAN-002", "confirm_now": True})
    s1, d1 = api(pas, "POST", f"/projects/{pid}/tracks/", {"track": "DELIVERY", "code": "COMPLETED"})
    check("RC3 D-5 两张合同时未确认覆盖不能记录完结（409）", s == 201 and s1 == 409 and (d1 or {}).get("code") == "confirm_coverage_required", (s, s1, d1))
    ps.goto(f"{BASE}/projects/{pid}")
    ps.wait_for_selector("text=交付与资金状态（项目总体）")
    check("RC3 D-5 销售页面提示多合同项目总体状态", "项目总体状态" in ps.inner_text("body") and "2 张有效合同" in ps.inner_text("body"))
    s_st, stages = api(pas, "GET", "/stage-defs/?track=DELIVERY")
    comp = [x for x in stages if x["code"] == "COMPLETED"][0]
    s_t, _ = api(pas, "PATCH", f"/stage-defs/{comp['id']}/", {"is_final": False})
    s_b, _ = api(pas, "POST", f"/projects/{pid}/tracks/", {"track": "DELIVERY", "code": "COMPLETED"})
    check("RC3 审查 P0-01 商务不能把完结阶段改为非完结（400），绕过后仍 409", s_t == 400 and s_b == 409, (s_t, s_b))
    s2, d2 = api(pas, "POST", f"/projects/{pid}/tracks/", {"track": "DELIVERY", "code": "COMPLETED", "confirm_all_covered": True})
    check("RC3 D-5 确认覆盖全部合同后记录完结并留痕", s2 == 201 and d2["event"]["covers_all_orders"] is True, (s2, d2))
    s3, o3 = api(pl, "POST", "/order-confirmations/", {"project": pid, "legal_entity": ents[0]["id"], "basis": "CONTRACT", "order_ref": "HT-LAN-003", "confirm_now": True})
    ps.reload()
    ps.wait_for_selector("text=交付与资金状态（项目总体）")
    check("RC3 审查 P1-02 完结后新增合同，页面提示完结需重新确认", s3 == 201 and "完结需重新确认" in ps.inner_text("body"), s3)
    ps.screenshot(path=f"{OUT}/14_rc3_sales_multi_order_coverage_stale.png", full_page=True)
    s_x, d_x = api(pas, "POST", f"/projects/{pid}/tracks/", {"track": "DELIVERY", "code": "COMPLETED"})
    check("RC3 审查 R75-01 失效后不确认重记完结被拒（409）", s_x == 409 and (d_x or {}).get("code") == "confirm_coverage_required", (s_x, d_x))
    s_n, _ = api(pas, "POST", "/stage-defs/", {"track": "DELIVERY", "code": "FAKE_DONE", "label": "已交付/完结", "sort": 99})
    check("RC3 审查 R75-03 不能新建与完结阶段同名的阶段（400）", s_n == 400, s_n)
    s, me_p = api(pl, "GET", f"/projects/{pid}/")
    check("RC3 合同确认后仍保持中标锁定（成交、sales_locked_at）", me_p["presale_phase"] == "成交" and me_p["sales_locked_at"], me_p.get("presale_phase"))

    # ---------- R03.1：ADMIN + LEADER 双角色浏览器验收（业务工作区 + 技术设置同时可用） ----------
    s_dual, dual_u = api(pa, "POST", "/users/", {"username": "dual_boss", "display_name": "高齐·双角色", "roles": ["ADMIN", "LEADER"], "password": PW})
    check("R03.1 管理员创建 ADMIN+LEADER 双角色账号", s_dual == 201 and set(dual_u.get("roles") or []) == {"ADMIN", "LEADER"}, (s_dual, dual_u))
    c_dual = new(1920, 1080)
    p_dual = login(c_dual, "dual_boss", PW)
    p_dual.wait_for_selector("text=经营与项目总览", timeout=15000)
    dual_nav = nav_labels(p_dual)
    check("R03.1 双角色首页进入业务总览且侧边栏含业务与系统设置", "报价中心" in dual_nav and "项目台账" in dual_nav and "系统设置" in dual_nav, dual_nav)
    s_dp, dp_list = api(p_dual, "GET", "/projects/")
    check("R03.1 双角色项目列表不为空（不再被 ADMIN 主角色拦截）", s_dp == 200 and len(dp_list) >= 1, (s_dp, len(dp_list or [])))
    p_dual.goto(BASE + "/settings")
    p_dual.wait_for_selector("text=账号与角色", timeout=15000)
    p_dual.wait_for_selector("text=报价模板验收", timeout=15000)
    check("R03.1 双角色可同时访问技术设置（账号与角色）与模板签收", "账号与角色" in p_dual.inner_text("body") and "报价模板验收" in p_dual.inner_text("body") and "合同模板验收" in p_dual.inner_text("body"))
    s_cs, cs_d = direct_signoff(p_dual, ents[0]["id"], "E2E：双角色负责人核对合同主体与条款后批准", contract=True)
    check("R03.1 双角色批准合同模板后接口立即返回已签收", s_cs == 201 and cs_d.get("contract_template_signed") is True and cs_d.get("contract_signoff_status", {}).get("status") == "SIGNED", (s_cs, cs_d))
    p_dual.screenshot(path=f"{OUT}/16_r031_dual_role_settings.png", full_page=True)

    # ---------- R03.2：真实 UI 闭环（助理另存提交团队模板 + 公司配置变更 → 负责人看差异/内嵌预览PDF/确认/批准 → 助理用新发布模板新建报价 + 历史PDF不变） ----------
    s_v1_before, v1_before = api(pas, "GET", f"/quote-revisions/{v1['id']}/")
    orig_v1_pdf_sha = v1_before.get("pdf_sha256")

    # 1) Assistant UI：在报价详情页点击「另存为常用模板」并提交团队共享审核
    pas.goto(f"{BASE}/quotes/{qids[0]}")
    pas.wait_for_selector("button:has-text('另存为常用模板')", timeout=15000)
    pas.click("button:has-text('另存为常用模板')")
    pas.wait_for_selector(".modal", timeout=10000)
    pas.locator(".modal .formfield:has-text('模板名称') input").fill("E2E团队标准润滑模板")
    pas.locator(".modal label:has-text('提交团队共享') input[type='radio']").check()
    chg_note_inp = pas.locator(".modal .formfield:has-text('提交说明') input")
    if chg_note_inp.count() > 0:
        chg_note_inp.fill("E2E 真实浏览器提交团队共享模板")
    pas.click(".modal button:has-text('保存并提交团队审核')")
    pas.wait_for_selector(".modal", state="detached", timeout=15000)
    check("R03.2 UI：商务助理在报价页保存并提交团队共享模板", True)

    # 2) Assistant UI：在设置页发起公司配置变更草稿、预览内嵌 PDF 并提交审核
    pas.goto(BASE + "/settings")
    pas.wait_for_selector("text=报价模板验收", timeout=15000)
    pas.locator("button:has-text('编辑信息与条款')").first.click()
    pas.wait_for_selector(".modal", timeout=10000)
    pas.locator(".modal .formfield:has-text('修改说明') input").fill("E2E 真实浏览器更新地址与海军蓝版式")
    pas.locator(".modal .formfield:has-text('PDF 主题色') select").select_option("navy")
    pas.locator(".modal .formfield:has-text('PDF 表格密度') select").select_option("compact")
    pas.locator(".modal .formfield:has-text('地址（中文') textarea").fill("E2E 审批通过新地址 99 号")
    pas.click(".modal button:has-text('保存候选草稿')")
    pas.wait_for_selector(".modal:has-text('草稿')", timeout=15000)
    pas.click(".modal button:has-text('预览候选 PDF')")
    pas.wait_for_selector(".modal iframe[title='候选 PDF 预览']", timeout=20000)
    check("R03.2 UI：商务助理保存候选草稿并在页面内嵌预览候选 PDF", pas.locator(".modal iframe[title='候选 PDF 预览']").count() == 1)
    pas.click(".modal button:has-text('提交负责人审核')")
    pas.wait_for_selector(".modal", state="detached", timeout=15000)

    # Assistant 在「我的提交」中看到正确状态
    pas.goto(BASE + "/template-approvals")
    pas.wait_for_selector("text=模板审批中心", timeout=15000)
    pas.click("button:has-text('我的提交')")
    pas.wait_for_selector("text=E2E团队标准润滑模板", timeout=15000)
    mine_body = pas.inner_text("body")
    check("R03.2 UI：商务助理在「我的提交」看到两条待审核申请", "E2E团队标准润滑模板" in mine_body and "待审核" in mine_body)

    # 3) Leader (ADMIN+LEADER) UI：查看团队模板版本差异并批准发布
    p_dual.goto(BASE + "/template-approvals")
    p_dual.wait_for_selector("text=模板审批中心", timeout=15000)
    p_dual.wait_for_selector("tr:has-text('E2E团队标准润滑模板')", timeout=15000)
    p_dual.locator("tr:has-text('E2E团队标准润滑模板')").first.click()
    p_dual.wait_for_selector("text=商务条款差异", timeout=15000)
    preset_panel_txt = p_dual.inner_text("body")
    check("R03.2 UI：负责人看到团队模板候选内容与版本对比", "商务条款差异" in preset_panel_txt and "产品行" in preset_panel_txt)
    p_dual.locator("textarea[placeholder*='审核意见']").fill("E2E 负责人核对团队模板版本差异无误批准发布")
    p_dual.click("button:has-text('批准并发布为正式版本')")
    p_dual.wait_for_selector("tr:has-text('E2E团队标准润滑模板')", state="detached", timeout=15000)
    check("R03.2 UI：负责人点击批准发布团队模板成功", True)

    # 4) Leader UI：查看公司配置变更差异 → 加载内嵌候选 PDF → 确认已核对 → 批准生效并自动签收
    p_dual.wait_for_selector("tr:has-text('公司正式配置变更')", timeout=15000)
    p_dual.locator("tr:has-text('公司正式配置变更')").first.click()
    p_dual.wait_for_selector("text=变更字段前后差异", timeout=15000)
    diff_body = p_dual.inner_text("body")
    check("R03.2 UI：负责人看到公司变更前后差异", "E2E 审批通过新地址 99 号" in diff_body)
    approve_btn = p_dual.locator("button:has-text('批准生效并自动签收')")
    check("R03.2 UI：未预览确认前批准按钮处于禁用状态", approve_btn.is_disabled())
    p_dual.click("button:has-text('加载内嵌候选 PDF 预览')")
    p_dual.wait_for_selector("iframe[title='候选 PDF 预览']", timeout=20000)
    check("R03.2 UI：仅加载预览未确认核对前批准按钮仍禁用", approve_btn.is_disabled())
    p_dual.click("button:has-text('确认已核对当前候选 PDF')")
    p_dual.wait_for_selector("text=本人已确认核对当前候选 PDF", timeout=15000)
    # 涉及合同主体字段（address）时，还需加载并确认候选合同 PDF 预览
    check("R03.2 UI：涉及合同字段但未核对合同预览前批准按钮仍禁用", approve_btn.is_disabled())
    p_dual.click("button:has-text('加载内嵌候选合同 PDF 预览')")
    p_dual.wait_for_selector("iframe[title='候选合同 PDF 预览']", timeout=20000)
    p_dual.click("button:has-text('确认已核对当前候选合同 PDF')")
    p_dual.wait_for_selector("text=本人已确认核对当前候选合同 PDF", timeout=15000)
    p_dual.locator("textarea[placeholder*='核对结果']").fill("E2E 负责人页面内嵌预览并确认候选PDF后批准生效")
    check("R03.2 UI：确认核对并填写意见后批准按钮启用", not approve_btn.is_disabled())
    approve_btn.click()
    p_dual.wait_for_selector("tr:has-text('公司正式配置变更')", state="detached", timeout=15000)
    p_dual.screenshot(path=f"{OUT}/17_r032_template_approvals.png", full_page=True)

    # 验证设置页已生效并自动签收
    p_dual.goto(BASE + "/settings")
    p_dual.wait_for_selector("text=报价模板验收", timeout=15000)
    s_ents_after, ents_after = api(p_dual, "GET", "/legal-entities/")
    ent0_after = next((e for e in ents_after if e["id"] == ents[0]["id"]), {})
    check(
        "R03.2 UI：批准后正式主体地址更新且自动形成有效签收",
        ent0_after.get("address") == "E2E 审批通过新地址 99 号"
        and (ent0_after.get("signoff_status") or {}).get("status") == "SIGNED"
        and (ent0_after.get("contract_signoff_status") or {}).get("status") == "SIGNED",
        ent0_after,
    )

    # 5) Assistant UI：返回报价中心使用新发布团队模板新建报价，同时验证真实浏览器断线/响应丢失重试反例（同 request_id 幂等不重复建单/计次）
    s_qb, qb_list = api(pas, "GET", "/quotations/")
    q_cnt_before = len(qb_list) if isinstance(qb_list, list) else len((qb_list or {}).get("results", []))
    s_pb, pb_list = api(pas, "GET", "/quote-presets/")
    e2e_pre = next((x for x in (pb_list or []) if x.get("name") == "E2E团队标准润滑模板"), {})
    usage_before = int(e2e_pre.get("usage_count") or 0)

    pas.goto(BASE + "/quotes")
    pas.wait_for_selector("button:has-text('常用模板')", timeout=15000)
    pas.click("button:has-text('常用模板')")
    pas.wait_for_selector("tr:has-text('E2E团队标准润滑模板')", timeout=15000)
    pas.locator("tr:has-text('E2E团队标准润滑模板') button:has-text('用此模板新建')").click()
    pas.wait_for_selector(".modal", timeout=10000)
    rec_inp = pas.locator(".modal .searchselect input[placeholder*='搜索客户名称']")
    rec_inp.click()
    rec_inp.fill("北方重工")
    pas.wait_for_selector(".modal .searchselect .ss-row:has-text('北方重工设备有限公司')", timeout=10000)
    pas.locator(".modal .searchselect .ss-row:has-text('北方重工设备有限公司')").first.click()

    seen_rids = []
    first_srv_status = []

    def _drop_first_response(route):
        body = json.loads(route.request.post_data or "{}")
        seen_rids.append(body.get("request_id"))
        if len(seen_rids) == 1:
            # 首次请求由服务端真实成功处理（落库建单并计次），但丢弃返回给浏览器的响应模拟断线/超时
            srv_resp = route.fetch()
            first_srv_status.append(srv_resp.status)
            route.abort("timedout")
            return
        route.continue_()

    js_err_before = len(js_errors)
    pas.route("**/api/quote-presets/*/apply/", _drop_first_response)
    try:
        # 第 1 次点击：服务端成功落库，但浏览器收到网络超时，弹窗保持打开且按钮恢复可点
        pas.click(".modal button:has-text('创建并编辑明细 →')")
        pas.wait_for_function("() => { const b = document.querySelector('.modal button.primary'); return b && !b.disabled && b.textContent.includes('创建并编辑明细'); }", timeout=15000)
        # 第 2 次点击：浏览器复用同一 request_id 重试，触发 200 幂等重放并跳转至同一报价编辑页
        pas.click(".modal button:has-text('创建并编辑明细 →')")
        pas.wait_for_url(re.compile(r"/quotes/\d+$"), timeout=15000)
    finally:
        pas.unroute("**/api/quote-presets/*/apply/", _drop_first_response)
        # 仅过滤本次主动 route.abort("timedout") 产生的预期控制台日志，不放行任何真实 JS 运行错误
        js_errors[js_err_before:] = [x for x in js_errors[js_err_before:] if "net::ERR_TIMED_OUT" not in x]

    pas.wait_for_selector("text=另存为常用模板", timeout=15000)
    check("R03.2 UI：商务助理使用新发布团队模板创建报价并进入编辑页", "/quotes/" in pas.url and str(qids[0]) != pas.url.rsplit("/", 1)[-1], pas.url)

    s_qa, qa_list = api(pas, "GET", "/quotations/")
    q_cnt_after = len(qa_list) if isinstance(qa_list, list) else len((qa_list or {}).get("results", []))
    s_pa, pa_list = api(pas, "GET", "/quote-presets/")
    e2e_pre_after = next((x for x in (pa_list or []) if x.get("name") == "E2E团队标准润滑模板"), {})
    usage_after = int(e2e_pre_after.get("usage_count") or 0)
    check(
        "R03.2 真实浏览器断线重试反例：服务端首请求成功但浏览器未收响应，重试复用相同 request_id、报价仅增1条且模板使用次数仅增1次",
        first_srv_status == [201]
        and len(seen_rids) == 2
        and bool(seen_rids[0])
        and seen_rids[0] == seen_rids[1]
        and q_cnt_after == q_cnt_before + 1
        and usage_after == usage_before + 1,
        {"first_srv_status": first_srv_status, "seen_rids": seen_rids, "q_delta": q_cnt_after - q_cnt_before, "usage_delta": usage_after - usage_before},
    )

    s_v1_after, v1_after = api(pas, "GET", f"/quote-revisions/{v1['id']}/")
    check("R03.2 历史冻结报价 PDF SHA256 在新配置生效后保持绝对不变", s_v1_after == 200 and v1_after.get("pdf_sha256") == orig_v1_pdf_sha, (orig_v1_pdf_sha, v1_after.get("pdf_sha256")))
    c_dual.close()

    # ---------- 匿名 ----------
    can_ = new()
    pz = can_.new_page()
    pz.goto(BASE + "/")
    for path in ["/projects/", "/quotations/", "/performances/", "/users/"]:
        r = pz.request.get(BASE + "/api" + path)
        check(f"匿名访问 {path} 被拒", r.status == 403, r.status)

    # ---------- 移动端 ----------
    cm = new(390, 844)
    pm = login(cm, "sales", PW)
    pm.wait_for_selector(".kpi")
    over = pm.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1")
    check("手机 390px 无页面级横向溢出（销售首页）", not over)
    pm.screenshot(path=f"{OUT}/10_mobile_sales.png", full_page=True)
    pm.goto(f"{BASE}/projects/{pid}")
    pm.wait_for_selector(".detailbanner")
    wide = pm.evaluate("""() => { const W = window.innerWidth; const out = [];
      document.querySelectorAll('body *').forEach(e => { const r = e.getBoundingClientRect(); if (r.right > W + 1 && !e.closest('.tablewrap')) out.push(e.tagName + '.' + e.className + ' ' + Math.round(r.right)); });
      return out.slice(0, 6); }""")
    check("手机 390px 项目详情无横向溢出", not pm.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"), wide)
    pm.screenshot(path=f"{OUT}/11_mobile_project.png", full_page=True)

    # ---------- 5 用户混合并发浏览 ----------
    pages = [pl, pas, ps, pf, p3]
    urls = ["/", "/projects", f"/projects/{pid}", "/execution", "/performance", "/cases"]
    t0 = time.time()
    for rnd in range(4):
        for i, p in enumerate(pages):
            u = urls[(rnd + i) % len(urls)]
            if u == "/cases" and p in (pf,):
                u = "/execution"
            p.goto(BASE + u)
        for p in pages:
            p.wait_for_load_state("networkidle")
    check(f"5 用户混合浏览 4 轮完成（{round(time.time() - t0, 1)}s）", True)
    b.close()

ok = [t for t in timings if t[2] and t[2] > 0]
api_ms = sorted(t[2] for t in ok if "/pdf" not in t[1] and "/render" not in t[1])
pdf_ms = sorted(t[2] for t in ok if "/render" in t[1] or "/pdf" in t[1])
p95 = lambda xs: round(xs[min(len(xs) - 1, int(len(xs) * 0.95))], 1) if xs else None
srv5xx = [t for t in timings if t[3] >= 500]
perf = {"api_requests": len(api_ms), "api_p50_ms": round(statistics.median(api_ms), 1) if api_ms else None, "api_p95_ms": p95(api_ms), "api_max_ms": round(max(api_ms), 1) if api_ms else None,
        "pdf_requests": len(pdf_ms), "pdf_p95_ms": p95(pdf_ms), "pdf_max_ms": round(max(pdf_ms), 1) if pdf_ms else None, "http_5xx": len(srv5xx)}
check(f"浏览器发起的 API 无 5xx（{len(timings)} 个请求）", not srv5xx, srv5xx[:3])
check(f"普通 API P95 ≤ 1000ms（实测 {perf['api_p95_ms']} ms）", perf["api_p95_ms"] is not None and perf["api_p95_ms"] <= 1000)
check(f"PDF 生成/下载 P95 ≤ 5000ms（实测 {perf['pdf_p95_ms']} ms）", perf["pdf_p95_ms"] is None or perf["pdf_p95_ms"] <= 5000)
check("浏览器无 JS 运行错误", not js_errors, js_errors[:5])
slowest = sorted(ok, key=lambda t: -t[2])[:25]
json.dump({"results": results, "perf": perf, "js_errors": js_errors, "slowest_api": slowest}, open(f"{OUT}/e2e_v21_lan_results.json", "w"), ensure_ascii=False, indent=1)
n = sum(r["pass"] for r in results)
print(f"\n{n}/{len(results)} PASS")
print(json.dumps(perf, ensure_ascii=False))
sys.exit(0 if n == len(results) else 1)
