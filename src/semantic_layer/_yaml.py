"""安全解码查询用的 YAML。词表、指标和取数文件都不能静默覆盖同名字段。"""

from __future__ import annotations

import yaml


class _UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise ValueError(f"第 {node.start_mark.line + 1} 行开始的映射含重复键")
        return result


def load_yaml(text: str):
    """在解码边界将解析故障统一成 ValueError，调用者决定报告还是隔离文件。"""
    try:
        return yaml.load(text, Loader=_UniqueLoader)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"第 {mark.line + 1} 行" if mark is not None else "位置未知"
        raise ValueError(f"{where}：{getattr(exc, 'problem', str(exc))}") from exc
    except (KeyError, IndexError, AttributeError, OverflowError, TypeError, RecursionError) as exc:
        # 显式 !!bool、!!int、!!timestamp 等标签的构造器可直接抛出 Python 异常。
        raise ValueError("YAML 标量格式错误或嵌套过深") from exc
