"""题库、缓存和报告共用的原子文件写入。"""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def write_json(path: Path, data, *, indent=2, lines=False, newline=True) -> None:
    """临时文件与目标同目录。序列化或替换失败时保留旧文件，异常由调用方处理。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=path.name + ".", delete=False)
    try:
        with temp:
            if lines:
                for title, value in data.items():
                    json.dump({title: value}, temp, ensure_ascii=False)
                    temp.write("\n")
            else:
                json.dump(data, temp, ensure_ascii=False, indent=indent)
                if newline:
                    temp.write("\n")
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)
