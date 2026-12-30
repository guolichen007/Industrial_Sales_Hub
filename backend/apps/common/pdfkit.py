"""PDF 基础设施：多字体 Profile 中文字体嵌入、并发安全、确定性输出、页码画布、私有存储。

R11 字体架构：
- A（博恩特 / Songti）：AR PL SungtiL GB（gbsn00lp.ttf）
- B（孚尔德 / Heiti）：WenQuanYi Micro Hei（wqy-microhei.ttc）
- C（科莱德 / Kaiti）：AR PL KaitiM GB（gkai00mp.ttf）
- DEFAULT（合同/业绩/历史兼容）：独立默认中文字体，与 A/B/C 互不干扰。

每个 Profile 独立注册、独立缓存（受线程锁保护），并发生成 A/B/C 报价时绝无全局字体状态竞争。
A/B/C 字体资产缺失时明确抛出 FontUnavailableError，绝不静默退回 DroidSansFallback。
"""
import hashlib
import json
import os
import re
import threading
import uuid
from pathlib import Path

from django.conf import settings
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.pdfgen.textobject import PDFTextObject

FONT = "CJK"
FONT_BOLD = "CJK-Bold"
LATIN = "LatinSans"
LATIN_BOLD = "LatinSans-Bold"

BUNDLED_DIR = Path(__file__).resolve().parent.parent.parent / "fonts"

_LATIN_CANDIDATES = [
    (str(BUNDLED_DIR / "DejaVuSans.ttf"), str(BUNDLED_DIR / "DejaVuSans-Bold.ttf")),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
]

_DEFAULT_CANDIDATES = [
    (str(BUNDLED_DIR / "DroidSansFallbackFull.ttf"), 0),
    (str(BUNDLED_DIR / "wqy-microhei.ttc"), 0),
    ("C:/Windows/Fonts/msyh.ttc", 0),
    ("C:/Windows/Fonts/simhei.ttf", 0),
    ("C:/Windows/Fonts/simsun.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0),
    ("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf", 0),
]

# R11 三家公司独立字体 Profile 规格（固定开源字体文件 + 校验与独立注册名）
FONT_PROFILE_SPECS = {
    "A": {
        "profile": "A",
        "alias": "Songti",
        "font": "CJK-Songti",
        "bold": "CJK-Songti-Bold",
        "filename": "gbsn00lp.ttf",
        "subfont_index": 0,
        "display_name": "AR PL SungtiL GB",
    },
    "B": {
        "profile": "B",
        "alias": "Heiti",
        "font": "CJK-Heiti",
        "bold": "CJK-Heiti-Bold",
        "filename": "wqy-microhei.ttc",
        "subfont_index": 0,
        "display_name": "WenQuanYi Micro Hei",
    },
    "C": {
        "profile": "C",
        "alias": "Kaiti",
        "font": "CJK-Kaiti",
        "bold": "CJK-Kaiti-Bold",
        "filename": "gkai00mp.ttf",
        "subfont_index": 0,
        "display_name": "AR PL KaitiM GB",
    },
}

_PROFILE_ALIASES = {
    "A": "A", "SONGTI": "A", "SONG": "A",
    "B": "B", "HEITI": "B", "HEI": "B",
    "C": "C", "KAITI": "C", "KAI": "C",
    "DEFAULT": "DEFAULT",
}

_FONT_NAME_TO_PROFILE = {
    "CJK-Songti": "A", "CJK-Songti-Bold": "A",
    "CJK-Heiti": "B", "CJK-Heiti-Bold": "B",
    "CJK-Kaiti": "C", "CJK-Kaiti-Bold": "C",
    FONT: "DEFAULT", FONT_BOLD: "DEFAULT",
}

_CJK_BOLD_FONTS = frozenset(spec["bold"] for spec in FONT_PROFILE_SPECS.values())


def _cjk_bold_stroke_width(font_size: float) -> float:
    """按字号计算 CJK 合成粗体微细描边宽度（pt），仅用于 A/B/C CJK Bold Profile。"""
    return round(min(0.28, max(0.10, float(font_size) * 0.015)), 4)


class _SyntheticBoldTextObject(PDFTextObject):
    """仅对 A/B/C CJK Bold Profile 启用 Fill+Stroke（2 Tr）合成加粗的局部 TextObject。

    - 描边颜色始终同步当前文字填充颜色。
    - 切换到 Regular / Latin 字体立即恢复普通填充模式（0 Tr）。
    - 初始化时显式复位为 0 Tr，再按当前字体同步，避免跨对象状态污染。
    """

    def __init__(self, canvas, x=0, y=0, direction=None):
        super().__init__(canvas, x=x, y=y, direction=direction)
        self._fillColorObj = getattr(canvas, "_fillColorObj", (0, 0, 0))
        self._textRenderMode = 0
        self._code.append("0 Tr")
        self._sync_synthetic_bold()

    def _sync_stroke_color(self):
        color = getattr(self, "_fillColorObj", None)
        if color is None:
            color = getattr(self._canvas, "_fillColorObj", (0, 0, 0))
        if color is not None:
            self.setStrokeColor(color)

    def _sync_synthetic_bold(self):
        if self._fontname in _CJK_BOLD_FONTS:
            sw = _cjk_bold_stroke_width(self._fontsize or 9.0)
            self._sync_stroke_color()
            self._code.append(f"{sw:g} w 1 j")
            if self._textRenderMode != 2:
                self.setTextRenderMode(2)
        else:
            if self._textRenderMode != 0:
                self.setTextRenderMode(0)

    def setFont(self, psfontname, size, leading=None):
        super().setFont(psfontname, size, leading=leading)
        self._sync_synthetic_bold()

    def _setFont(self, psfontname, size):
        super()._setFont(psfontname, size)
        self._sync_synthetic_bold()

    def setFillColor(self, aColor, alpha=None):
        super().setFillColor(aColor, alpha=alpha)
        if self._fontname in _CJK_BOLD_FONTS:
            self._sync_stroke_color()

    def setFillGray(self, gray, alpha=None):
        super().setFillGray(gray, alpha=alpha)
        if self._fontname in _CJK_BOLD_FONTS:
            self._sync_stroke_color()

    def setFillColorCMYK(self, c, m, y, k, alpha=None):
        super().setFillColorCMYK(c, m, y, k, alpha=alpha)
        if self._fontname in _CJK_BOLD_FONTS:
            self._sync_stroke_color()

_lock = threading.RLock()
_profiles: dict[str, dict] = {}
_latin_info: dict | None = None
_registered = None  # 兼容旧代码只读检查（指向 DEFAULT Profile）


class FontUnavailableError(RuntimeError):
    """正式报价所需字体资产缺失或损坏：明确拒绝，绝不静默退回 DroidSansFallback。"""


def _normalize_profile(profile=None, font_name: str | None = None) -> str:
    if profile:
        key = _PROFILE_ALIASES.get(str(profile).strip().upper())
        if key:
            return key
        raise FontUnavailableError(f"未知字体 Profile：{profile}")
    if font_name and font_name in _FONT_NAME_TO_PROFILE:
        return _FONT_NAME_TO_PROFILE[font_name]
    return "DEFAULT"


def _ensure_latin() -> dict:
    global _latin_info
    if _latin_info is not None:
        return _latin_info
    latin_cands = [(settings.PDF_LATIN_FONT_PATH, settings.PDF_LATIN_FONT_PATH)] if settings.PDF_LATIN_FONT_PATH else []
    for reg, bold in latin_cands + _LATIN_CANDIDATES:
        if reg and os.path.exists(reg):
            try:
                lf = TTFont(LATIN, reg)
                pdfmetrics.registerFont(lf)
                pdfmetrics.registerFont(TTFont(LATIN_BOLD, bold if (bold and os.path.exists(bold)) else reg))
                _latin_info = {
                    "latin": LATIN,
                    "latin_bold": LATIN_BOLD,
                    "latin_path": Path(reg).name,
                    "latin_cmap": frozenset(lf.face.charToGlyph.keys()),
                }
                return _latin_info
            except Exception:  # noqa: BLE001
                continue
    _latin_info = {"latin": None, "latin_bold": None, "latin_path": None, "latin_cmap": frozenset()}
    return _latin_info


def _register_strict_profile(key: str) -> dict:
    spec = FONT_PROFILE_SPECS[key]
    font_path = BUNDLED_DIR / spec["filename"]
    if not font_path.is_file():
        raise FontUnavailableError(
            f"缺少模板 {key}（{spec['alias']}）所需的开源字体资产 {spec['filename']}（预期路径：{font_path}），"
            "已拒绝退回 DroidSansFallback。"
        )
    try:
        idx = spec["subfont_index"]
        tf_reg = TTFont(spec["font"], str(font_path), subfontIndex=idx)
        pdfmetrics.registerFont(tf_reg)
        tf_bold = TTFont(spec["bold"], str(font_path), subfontIndex=idx)
        pdfmetrics.registerFont(tf_bold)
    except Exception as exc:  # noqa: BLE001
        raise FontUnavailableError(f"加载模板 {key} 字体 {spec['filename']} 失败：{exc}") from exc

    lat = _ensure_latin()
    if not lat["latin"]:
        raise FontUnavailableError("缺少拉丁混排字体 DejaVuSans，无法确保英文与金额排版一致性。")

    # 仅针对 GB2312 之外极少数生僻汉字提供 WenQuanYi Micro Hei 单字补齐（绝不退回 DroidSansFallback）
    ext_fallback = None
    ext_fallback_bold = None
    ext_fallback_cmap = frozenset()
    if key != "B":
        b_prof = _profiles.get("B") or _register_strict_profile("B")
        ext_fallback = b_prof["font"]
        ext_fallback_bold = b_prof["bold"]
        ext_fallback_cmap = b_prof["cmap"]

    info = {
        "profile": key,
        "alias": spec["alias"],
        "display_name": spec["display_name"],
        "font": spec["font"],
        "bold": spec["bold"],
        "embedded": True,
        "path": spec["filename"],
        "subfont_index": spec["subfont_index"],
        "cmap": frozenset(tf_reg.face.charToGlyph.keys()),
        "latin": lat["latin"],
        "latin_bold": lat["latin_bold"],
        "latin_path": lat["latin_path"],
        "latin_cmap": lat["latin_cmap"],
        "cjk_fallback": ext_fallback,
        "cjk_fallback_bold": ext_fallback_bold,
        "cjk_fallback_cmap": ext_fallback_cmap,
        "strict_latin_ascii": True,
    }
    _profiles[key] = info
    return info


def _register_default_profile() -> dict:
    global _registered
    paths = []
    if settings.PDF_FONT_PATH:
        paths.append((settings.PDF_FONT_PATH, 0))
    paths += _DEFAULT_CANDIDATES
    lat = _ensure_latin()
    for path, idx in paths:
        if path and os.path.exists(path):
            try:
                f = TTFont(FONT, path, subfontIndex=idx)
                pdfmetrics.registerFont(f)
                pdfmetrics.registerFont(TTFont(FONT_BOLD, path, subfontIndex=idx))
                info = {
                    "profile": "DEFAULT",
                    "alias": "Default",
                    "display_name": Path(path).name,
                    "font": FONT,
                    "bold": FONT_BOLD,
                    "embedded": True,
                    "path": Path(path).name,
                    "subfont_index": idx,
                    "cmap": frozenset(f.face.charToGlyph.keys()),
                    "latin": lat["latin"],
                    "latin_bold": lat["latin_bold"],
                    "latin_path": lat["latin_path"],
                    "latin_cmap": lat["latin_cmap"],
                    "cjk_fallback": None,
                    "cjk_fallback_bold": None,
                    "cjk_fallback_cmap": frozenset(),
                    "strict_latin_ascii": False,
                }
                _profiles["DEFAULT"] = info
                _registered = info
                return info
            except Exception:  # noqa: BLE001
                continue
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    info = {
        "profile": "DEFAULT",
        "alias": "Default",
        "display_name": "STSong-Light(CID)",
        "font": "STSong-Light",
        "bold": "STSong-Light",
        "embedded": False,
        "path": "STSong-Light(CID)",
        "subfont_index": 0,
        "cmap": frozenset(),
        "latin": None,
        "latin_bold": None,
        "latin_path": None,
        "latin_cmap": frozenset(),
        "cjk_fallback": None,
        "cjk_fallback_cmap": frozenset(),
        "strict_latin_ascii": False,
    }
    _profiles["DEFAULT"] = info
    _registered = info
    return info


def register_fonts(profile=None) -> dict:
    """并发安全地注册并获取指定 Profile（A/B/C/Songti/Heiti/Kaiti/DEFAULT）的字体配置。"""
    key = _normalize_profile(profile)
    if key in _profiles:
        return _profiles[key]
    with _lock:
        if key in _profiles:
            return _profiles[key]
        if key in FONT_PROFILE_SPECS:
            return _register_strict_profile(key)
        return _register_default_profile()


def get_font_profile(profile=None, font_name: str | None = None) -> dict:
    key = _normalize_profile(profile, font_name=font_name)
    return register_fonts(key)


# 常见异体/兼容字映射：当目标模板字体（如 GB2312 楷体/宋体）缺少异体字但包含规范简体字时自动归一，避免单字跳变黑体
_CJK_VARIANT_MAP = {
    "徳": "德",
    "髙": "高",
    "﨑": "崎",
    "峯": "峰",
    "啓": "启",
    "眞": "真",
    "內": "内",
}


def _styled_runs(text: str, profile=None, font_name: str | None = None) -> list[tuple[str, str]]:
    """按目标 Profile 的独立 cmap 切分文本，返回 [(role, segment)]，role ∈ {'cjk', 'latin', 'fallback'}。"""
    prof = get_font_profile(profile, font_name=font_name)
    if not prof.get("latin"):
        return [("cjk", text)]
    cjk_cmap = prof["cmap"]
    lat_cmap = prof["latin_cmap"]
    fb_cmap = prof["cjk_fallback_cmap"]
    strict_ascii = prof["strict_latin_ascii"]

    out, cur, cur_role = [], "", None
    for ch in text:
        o = ord(ch)
        if o not in cjk_cmap and ch in _CJK_VARIANT_MAP and ord(_CJK_VARIANT_MAP[ch]) in cjk_cmap:
            ch = _CJK_VARIANT_MAP[ch]
            o = ord(ch)
        if ch.isspace():
            role = cur_role if cur_role is not None else "cjk"
        elif strict_ascii and o < 0x80 and o in lat_cmap:
            # A/B/C 报价模板：ASCII 英文、数字、金额与技术单位统一走 DejaVuSans 混排，与金额单行测量同源一致
            role = "latin"
        elif o in cjk_cmap:
            role = "cjk"
        elif o in lat_cmap:
            role = "latin"
        elif o in fb_cmap and prof.get("cjk_fallback"):
            role = "fallback"
        elif o < 0x80 and o in lat_cmap:
            role = "latin"
        else:
            role = "cjk"
        if cur_role is None or role == cur_role:
            cur += ch
        else:
            out.append((cur_role, cur))
            cur = ch
        cur_role = role
    if cur:
        out.append((cur_role or "cjk", cur))
    return out


def _runs(text: str, profile=None, font_name: str | None = None):
    """兼容接口：返回 [(use_latin: bool, segment)]。"""
    return [(role == "latin", seg) for role, seg in _styled_runs(text, profile=profile, font_name=font_name)]


def _font_for_role(prof: dict, role: str, base_font: str, bold: bool) -> str:
    is_bold = bool(bold or (base_font and base_font == prof.get("bold")))
    if role == "latin" and prof.get("latin"):
        return prof["latin_bold"] if is_bold else prof["latin"]
    if role == "fallback" and prof.get("cjk_fallback"):
        return (prof.get("cjk_fallback_bold") or prof["cjk_fallback"]) if is_bold else prof["cjk_fallback"]
    return prof["bold"] if is_bold else prof["font"]


_TECH_UNIT_UNITS = r"(?:MPa|kPa|GPa|Pa|kW|MW|kHz|MHz|Hz|kV|mV|V|mA|A|mm|cm|km|kg|mg|L/min|m³/h|r/min|rpm|N·m|Nm|kN|℃|°C|%)"
_TECH_UNIT_CORE = r"(?:IP\d{2}[A-Z]?|-?\d+(?:\.\d+)?(?:\s*" + _TECH_UNIT_UNITS + r")(?:/\d+(?:\.\d+)?" + _TECH_UNIT_UNITS + r")?)"
_TECH_UNIT_RE = re.compile(_TECH_UNIT_CORE)
_TECH_UNIT_SPACE_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s+(" + _TECH_UNIT_UNITS + r")")
_TOKEN_RE = re.compile(
    _TECH_UNIT_CORE
    + r"|[A-Za-z0-9_·./-]+"
    + r"|\s+"
    + r"|."
)
_NO_LINE_START = set("），。；：、》」】.,;:!?)]}%℃°")


def mixed_width(text: str, font: str, size: float, bold: bool = False, profile=None) -> float:
    """使用与 mx() 完全相同的 Profile 与混排字体测量字符串宽度（单位 pt）。"""
    if not text:
        return 0.0
    prof = get_font_profile(profile, font_name=font)
    total = 0.0
    for role, seg in _styled_runs(text, profile=prof["profile"]):
        total += pdfmetrics.stringWidth(seg, _font_for_role(prof, role, font, bold), size)
    return total


def _split_oversized_token(tok: str, avail_pt: float, font: str, size: float, bold: bool, profile=None) -> list[str]:
    """当单个超长型号/编码超过列宽时，优先在自然分隔符（-、_、/、.）处拆分，
    保持内置技术表达（如 25MPa、16L/min、380V/50Hz）不被拆断；仅当单段仍超宽时才按字符安全降级，绝不裁切。"""
    if mixed_width(tok, font, size, bold, profile=profile) <= avail_pt:
        return [tok]
    pieces = []
    pos = 0
    for m in _TECH_UNIT_RE.finditer(tok):
        if m.start() > pos:
            pieces.extend(re.findall(r"[^-_/.]+[-_/.]?", tok[pos : m.start()]))
        pieces.append(m.group(0))
        pos = m.end()
    if pos < len(tok):
        pieces.extend(re.findall(r"[^-_/.]+[-_/.]?", tok[pos:]))
    pieces = [p for p in pieces if p]

    lines, cur = [], ""
    for p in pieces:
        if cur and mixed_width(cur + p, font, size, bold, profile=profile) <= avail_pt:
            cur += p
        elif not cur and mixed_width(p, font, size, bold, profile=profile) <= avail_pt:
            cur = p
        else:
            if cur:
                lines.append(cur)
                cur = ""
            if mixed_width(p, font, size, bold, profile=profile) <= avail_pt:
                cur = p
            else:
                buf = ""
                for ch in p:
                    if buf and mixed_width(buf + ch, font, size, bold, profile=profile) > avail_pt:
                        lines.append(buf)
                        buf = ch
                    else:
                        buf += ch
                cur = buf
    if cur:
        lines.append(cur)
    return lines or [tok]


def wrap_mixed_text(text: str, avail_pt: float, font: str, size: float, bold: bool = False, profile=None) -> str:
    """基于实际 Profile 混排字体宽度与列可用宽度的确定性换行器。"""
    if text is None:
        return ""
    s = str(text)
    if not s or avail_pt <= 8:
        return s
    prof = get_font_profile(profile, font_name=font)
    pk = prof["profile"]
    s = _TECH_UNIT_SPACE_RE.sub(lambda m: f"{m.group(1)}\u00a0{m.group(2)}", s)
    usable = max(avail_pt - 1.5, 8.0)
    out_lines = []
    for raw_line in s.split("\n"):
        if not raw_line:
            out_lines.append("")
            continue
        if mixed_width(raw_line, font, size, bold, profile=pk) <= usable:
            out_lines.append(raw_line)
            continue
        tokens = _TOKEN_RE.findall(raw_line)
        cur = ""
        for tok in tokens:
            if tok.isspace():
                if not cur:
                    continue
                if mixed_width(cur + " ", font, size, bold, profile=pk) <= usable:
                    cur += " "
                else:
                    out_lines.append(cur.rstrip())
                    cur = ""
                continue
            cand = cur + tok
            if mixed_width(cand, font, size, bold, profile=pk) <= usable:
                cur = cand
                continue
            if len(tok) == 1 and tok in _NO_LINE_START and cur and mixed_width(cand, font, size, bold, profile=pk) <= usable + size * 0.4:
                cur = cand
                continue
            if cur:
                out_lines.append(cur.rstrip())
                cur = ""
            if mixed_width(tok, font, size, bold, profile=pk) <= usable:
                cur = tok
            else:
                parts = _split_oversized_token(tok, usable, font, size, bold, profile=pk)
                out_lines.extend(parts[:-1])
                cur = parts[-1]
        if cur:
            out_lines.append(cur.rstrip())
    return "\n".join(out_lines)


def _protect_tech_units(text: str) -> str:
    if not text:
        return text
    return _TECH_UNIT_SPACE_RE.sub(lambda m: f"{m.group(1)}\u00a0{m.group(2)}", text)


def mx(text, bold=False, *, prewrapped=False, profile=None) -> str:
    """转义 + 按指定 Profile 进行中英文字体混排标记，供 Paragraph 使用。"""
    from xml.sax.saxutils import escape

    prof = get_font_profile(profile)
    raw = "" if text is None else str(text)
    text = raw if prewrapped else _protect_tech_units(raw)
    parts = []
    for role, seg in _styled_runs(text, profile=prof["profile"]):
        e = escape(seg).replace("\n", "<br/>")
        if role == "latin" and prof.get("latin"):
            parts.append(f"<font name='{prof['latin_bold'] if bold else prof['latin']}'>{e}</font>")
        elif role == "fallback" and prof.get("cjk_fallback"):
            fb_font = (prof.get("cjk_fallback_bold") or prof["cjk_fallback"]) if bold else prof["cjk_fallback"]
            parts.append(f"<font name='{fb_font}'>{e}</font>")
        elif bold:
            parts.append(f"<font name='{prof['bold']}'>{e}</font>")
        else:
            parts.append(e)
    return "".join(parts)


def draw_mixed(c, x, y, text, font, size, align="left", profile=None, bold=False):
    prof = get_font_profile(profile, font_name=font)
    is_bold = bool(bold or (font and font == prof.get("bold")))
    runs = _styled_runs(text, profile=prof["profile"])
    widths = [pdfmetrics.stringWidth(seg, _font_for_role(prof, role, font, is_bold), size) for role, seg in runs]
    total = sum(widths)
    if align == "right":
        x -= total
    elif align == "center":
        x -= total / 2
    for (role, seg), w in zip(runs, widths):
        c.setFont(_font_for_role(prof, role, font, is_bold), size)
        c.drawString(x, y, seg)
        x += w


def canonical_json(data) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def make_numbered_canvas(footer_left: str, font: str, color=(0.45, 0.5, 0.55), profile=None):
    """两遍渲染以输出“第 x 页 / 共 y 页”，页脚使用与正文相同的字体 Profile。"""
    prof_key = _normalize_profile(profile, font_name=font)
    use_synthetic_bold = prof_key in FONT_PROFILE_SPECS

    class NumberedCanvas(rl_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            kwargs.setdefault("invariant", 1)
            super().__init__(*args, **kwargs)
            self._saved = []

        if use_synthetic_bold:
            def beginText(self, x=0, y=0, direction=None):
                return _SyntheticBoldTextObject(self, x, y, direction=direction)

            def drawText(self, aTextObject):
                self.saveState()
                try:
                    super().drawText(aTextObject)
                finally:
                    self.restoreState()

        def showPage(self):
            self._saved.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._saved)
            for state in self._saved:
                self.__dict__.update(state)
                self._draw_footer(total)
                super().showPage()
            super().save()

        def _draw_footer(self, total):
            w, _h = self._pagesize
            self.saveState()
            self.setFillColorRGB(*color)
            self.setStrokeColorRGB(0.85, 0.87, 0.9)
            self.line(15 * mm, 13 * mm, w - 15 * mm, 13 * mm)
            draw_mixed(self, 15 * mm, 9 * mm, footer_left[:90], font, 7.5, profile=prof_key)
            draw_mixed(self, w - 15 * mm, 9 * mm, f"第 {self._pageNumber} 页 / 共 {total} 页", font, 7.5, align="right", profile=prof_key)
            self.restoreState()

    return NumberedCanvas


def store_private(subdir: str, data: bytes, suffix=".pdf") -> str:
    """原子写入私有目录，返回 storage_key（随机名，不可猜测）。"""
    key = f"{subdir}/{uuid.uuid4().hex}{suffix}"
    path = settings.PRIVATE_STORAGE_DIR / key
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return key


def read_private(key: str) -> bytes:
    base = settings.PRIVATE_STORAGE_DIR.resolve()
    path = (settings.PRIVATE_STORAGE_DIR / key).resolve()
    if base not in path.parents:
        raise FileNotFoundError(key)
    return path.read_bytes()
