"""Intent determines consent, never the truth of the proposed experience."""

from .prompts import EXTRACT


def disposition(*, detected, confidence, explicit, ambiguous, denied, threshold):
    if not 0 <= threshold <= 1 or not 0 <= confidence <= 1:
        raise ValueError("invalid confidence threshold")
    if denied:
        return "rejected"
    if not detected:
        return "skipped"
    if ambiguous:
        return "pending"
    return "accepted" if confidence >= threshold else "pending"


PROMPT = (
    EXTRACT
    + """
以 latest_user_event_id 对应的最新用户消息判断长期保存意图，历史只用于解析指代。
允许用户明确要求或表达稳定偏好、可复用经验的意图。explicit 表示用户明确要求长期保存或修改。
只适用于本次或明确拒绝记忆时 denied=true。无保存意图 detected=false。
指代、适用范围、内容不明确时 ambiguous=true。顶层 confidence 表示意图明确度。
用户只提供未执行的方法时，outcome 写尚未验证。"""
)
