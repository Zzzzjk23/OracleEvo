"""R2：独立于 SQLite 的参考求值器。按 SQLite 文档实现语义，用 sqlglot 解析，不做优化。"""
from refsem.engine.database import Database

__all__ = ["Database"]
