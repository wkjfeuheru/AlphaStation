"""Collect explicitly written task files until the current attempt commits its outputs."""

from pathlib import PurePosixPath
import httpx

from ...runtime.tasks.task_graph import require


def checked_name(name):
    require(
        isinstance(name, str)
        and 0 < len(name) <= 180
        and "\\" not in name
        and not PurePosixPath(name).is_absolute()
        and all(x not in {"", ".", ".."} for x in name.split("/")),
        "invalid_argument",
        "需要工作区内的相对文件名",
    )
    return name


def collect(workspace, args):
    name = checked_name(args["name"])
    kind = args.get("kind", "file")
    require(kind in {"chart", "file", "analysis", "facts", "evidence"}, "invalid_argument", "产物类型无效")
    if "sandbox_file" in args:
        path = checked_name(args["sandbox_file"])
        with httpx.Client(transport=httpx.HTTPTransport(uds="/broker/service.sock"), timeout=25) as client:
            result = client.post("http://sandbox/file", json={"workspace": str(workspace), "path": path})
            require(result.is_success, "not_found", "未能读取沙箱输出文件")
            raw = result.content
    else:
        text = args.get("content")
        require(isinstance(text, str), "invalid_argument", "请提供文件正文或沙箱文件名")
        raw = text.encode()
    require(len(raw) <= 10 * 1024 * 1024, "payload_too_large", "单次写入上限 10 MiB")
    return name, kind, args.get("mime", "application/octet-stream"), raw
