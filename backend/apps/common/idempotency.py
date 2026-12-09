"""R02：写接口稳定幂等。

协议：
- 请求体/头携带 request_id（每资源命名空间内唯一）；
- payload 规范化哈希 = sha256(canonical_json(payload))（键排序，与快照同一规范化器）；
- 同 key 同 payload → 返回原响应（replayed=True，200）；
- 同 key 不同 payload → 409 idempotency_conflict；
- 并发同 key：先插入 PENDING 占位（unique 约束兜底），副作用完成后回填 DONE；
  冲突方若对方已 DONE 则重放，若 PENDING 则 409 idempotency_inflight；
- 副作用失败 → 删除占位，允许客户端重试。
"""
from django.db import IntegrityError, transaction

from apps.common.errors import BusinessError
from apps.common.pdfkit import canonical_json, sha256_bytes


def payload_hash(payload: dict) -> str:
    return sha256_bytes(canonical_json(payload))  # canonical_json 已返回 UTF-8 bytes


def _scoped_key(resource: str, request_key: str, user_id=None) -> str:
    if user_id is not None:
        return f"{resource}:u{user_id}:{request_key}"[:160]
    return f"{resource}:{request_key}"[:160]


def run_idempotent(resource: str, request_key: str, payload: dict, build, *, user_id=None, legacy_owner_check=None):
    """返回 (response_dict, replayed: bool)。build 为无参副作用函数，返回可 JSON 序列化的响应体。
    R03.2-FINAL-CLOSURE：传入 user_id 时按用户隔离幂等键（resource:u<uid>:key），
    跨用户不共享缓存；若存在旧版未绑定用户的记录，仅在 legacy_owner_check 确认归属当前用户时重放。"""
    from .models import IdempotencyRecord

    key = _scoped_key(resource, request_key, user_id=user_id)
    ph = payload_hash(payload)

    # 兼容旧版未绑定 user 的幂等记录：仅当归属当前用户时才重放/报冲突，绝不跨用户返回缓存
    if user_id is not None and not IdempotencyRecord.objects.filter(key=key).exists():
        legacy_key = _scoped_key(resource, request_key, user_id=None)
        legacy = IdempotencyRecord.objects.filter(key=legacy_key).first()
        if legacy is not None and callable(legacy_owner_check) and legacy_owner_check(legacy):
            if legacy.payload_hash != ph:
                raise BusinessError("该请求标识已用于不同内容：请更换请求标识或核对是否重复提交。", code="idempotency_conflict", http_status=409)
            if legacy.status == IdempotencyRecord.DONE:
                return legacy.response_json, True
            raise BusinessError("相同请求正在处理中，请稍后刷新查看结果。", code="idempotency_inflight", http_status=409)

    try:
        with transaction.atomic():
            IdempotencyRecord.objects.create(key=key, payload_hash=ph, response_json={}, status=IdempotencyRecord.PENDING)
    except IntegrityError:
        rec = IdempotencyRecord.objects.get(key=key)
        if rec.payload_hash != ph:
            raise BusinessError("该请求标识已用于不同内容：请更换请求标识或核对是否重复提交。", code="idempotency_conflict", http_status=409)
        if rec.status == IdempotencyRecord.DONE:
            return rec.response_json, True
        raise BusinessError("相同请求正在处理中，请稍后刷新查看结果。", code="idempotency_inflight", http_status=409)
    try:
        resp = build()
    except Exception:
        IdempotencyRecord.objects.filter(key=key).delete()
        raise
    IdempotencyRecord.objects.filter(key=key).update(response_json=resp, status=IdempotencyRecord.DONE)
    return resp, False


def lookup_done(resource, request_key, payload, *, user_id=None, legacy_owner_check=None):
    """重放预检（用于需要在加锁/校验前判重的场景）：
    - 无记录 → None（首次执行）；
    - DONE 且同 payload → 返回存储的响应体（重放）；
    - DONE 但 payload 不同 → 409 idempotency_conflict；
    - PENDING → 409 idempotency_inflight。"""
    from .models import IdempotencyRecord

    key = _scoped_key(resource, request_key, user_id=user_id)
    rec = IdempotencyRecord.objects.filter(key=key).first()
    if rec is None and user_id is not None and callable(legacy_owner_check):
        legacy = IdempotencyRecord.objects.filter(key=_scoped_key(resource, request_key, user_id=None)).first()
        if legacy is not None and legacy_owner_check(legacy):
            rec = legacy
    if rec is None:
        return None
    if rec.payload_hash != payload_hash(payload):
        raise BusinessError("该请求标识已用于不同内容：请更换请求标识或核对是否重复提交。", code="idempotency_conflict", http_status=409)
    if rec.status == IdempotencyRecord.DONE:
        return rec.response_json
    raise BusinessError("相同请求正在处理中，请稍后刷新查看结果。", code="idempotency_inflight", http_status=409)


def request_id_of(request):
    """从请求体或 X-Request-Id 头提取稳定请求标识（≤80 字符）。"""
    from apps.common.params import str_param

    if isinstance(request.data, dict):
        rid = request.data.get("request_id")
        if rid:
            return str_param(rid, "request_id", 80)
    rid = request.headers.get("X-Request-Id")
    if rid:
        return str_param(rid, "X-Request-Id", 80)
    return None
