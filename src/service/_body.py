"""本机流式页和独立 HTTP 服务共用的定长请求解码。"""

import json
from http.client import HTTPMessage
from typing import BinaryIO


def read_json(headers: HTTPMessage, stream: BinaryIO, limit: int) -> tuple[int, object]:
    """返回状态码和 JSON 值。请求不完整或有歧义时返回错误详情，不交给核查器。"""
    def unique_fields(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("重复字段")
        return obj

    def invalid_constant(value):
        raise ValueError("不接受非有限数")

    # 单线程运行器只支持固定长度，检查必须早于 read，尤其不能传入负数。
    if "Transfer-Encoding" in headers:
        return 400, {"detail": "不支持 Transfer-Encoding，请提供 Content-Length"}
    sizes = headers.get_all("Content-Length", [])
    if not sizes:
        return 411, {"detail": "缺少 Content-Length"}
    size = sizes[0].strip(" \t")
    if len(sizes) != 1 or not size.isascii() or not size.isdecimal():
        return 400, {"detail": "Content-Length 应为单个十进制字节数"}
    size = size.lstrip("0")
    if not size:
        return 400, {"detail": "请求体不能为空"}
    # 一个 ASCII 字符可转义为六字节。另给 JSON 外壳留余量，
    # 业务入口仍按解码后的题面检查。先比位数，避免转换超长整数。
    max_bytes = 6 * limit + 128
    if len(size) > len(str(max_bytes)) or int(size) > max_bytes:
        return 413, {"detail": f"请求体超过 {max_bytes} 字节"}

    length = int(size)
    try:
        raw = stream.read(length)
    except TimeoutError:
        return 408, {"detail": "读取请求体超时"}
    if len(raw) != length:
        return 400, {"detail": "请求体短于声明的 Content-Length"}
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields,
                             parse_constant=invalid_constant)
    except (ValueError, RecursionError):
        return 400, {"detail": "请求体须为合法 UTF-8 JSON，且字段不能重复"}
    return 200, payload
