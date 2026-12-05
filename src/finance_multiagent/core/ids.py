import secrets
import time
import uuid

LOCAL_USER_ID = uuid.UUID("01900000-0000-7000-8000-000000000001")
PREFIXES = {
    "res": "res_", "rv": "rv_", "rp": "rp_", "pa": "pa_", "dv": "dv_", "ex": "ex_",
    "ev": "ev_", "kb": "kb_", "fb": "fb_", "mem": "mem_", "del": "del_",
    'ins': 'ins_',
    'prun': 'prun_',
    "ws": "ws_", "th": "th_", "tu": "tu_", "pl": "pl_", "tk": "tk_", "tr": "tr_",
    "art": "art_", "apr": "apr_", "file": "file_", "job": "job_", "prv": "prv_",
    "au": "au_", "ntf": "ntf_", "us": "us_", "req": "req_",
}


def new_uuid():
    millis = int(time.time() * 1000)
    value = bytearray(millis.to_bytes(6, "big") + secrets.token_bytes(10))
    value[6] = (value[6] & 0x0F) | 0x70
    value[8] = (value[8] & 0x3F) | 0x80
    return uuid.UUID(bytes=bytes(value))


def encode_id(kind, value):
    if kind == "us" and value == LOCAL_USER_ID:
        return "us_local"
    return PREFIXES[kind] + value.hex


def decode_id(kind, public):
    if kind == "us" and public == "us_local":
        return LOCAL_USER_ID
    prefix = PREFIXES[kind]
    if not public.startswith(prefix):
        raise ValueError("id prefix")
    return uuid.UUID(hex=public[len(prefix):])
