"""二进制文件直通渲染器：避免 DRF 在客户端携带严格 Accept（如 application/pdf、xlsx）时返回 406 Not Acceptable。

视图返回 Django HttpResponse 时 DRF 不会调用 render()，仅在内容协商阶段匹配 media_type；
保留 JSONRenderer 首位以保证业务错误（400/403/409）仍返回标准 JSON。
"""
import json

from rest_framework.renderers import BaseRenderer, JSONRenderer


class _BinaryPassthroughRenderer(BaseRenderer):
    charset = None
    render_style = "binary"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        if data is None:
            return b""
        if isinstance(data, (bytes, bytearray)):
            return bytes(data)
        # 业务异常（400/403/404/409）经 DRF 返回 dict/list 时仍输出 UTF-8 JSON，供前端解析错误提示
        if isinstance(data, (dict, list)):
            resp = (renderer_context or {}).get("response")
            if resp is not None:
                resp["Content-Type"] = "application/json; charset=utf-8"
            return json.dumps(data, ensure_ascii=False).encode("utf-8")
        return str(data).encode("utf-8")


class PDFRenderer(_BinaryPassthroughRenderer):
    media_type = "application/pdf"
    format = "pdf"


class XLSXRenderer(_BinaryPassthroughRenderer):
    media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    format = "xlsx"


class OctetStreamRenderer(_BinaryPassthroughRenderer):
    media_type = "application/octet-stream"
    format = "bin"


class PNGRenderer(_BinaryPassthroughRenderer):
    media_type = "image/png"
    format = "png"


class JPEGRenderer(_BinaryPassthroughRenderer):
    media_type = "image/jpeg"
    format = "jpg"


BINARY_RENDERERS = [
    JSONRenderer,
    PDFRenderer,
    XLSXRenderer,
    OctetStreamRenderer,
    PNGRenderer,
    JPEGRenderer,
]
