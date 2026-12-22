"""在 PyCharm 中运行本文件，或在项目目录执行 python start.py。"""
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent
ENV_NAME = "edu-rag-bj30"


def project_python():
    """优先使用当前已选的项目环境，再查找本机的 Conda 环境。"""
    current = Path(sys.executable).resolve()
    prefix = Path(sys.prefix)
    if os.name != "nt" or prefix.name == ENV_NAME:
        return current
    for folder in (prefix.parent, prefix / "envs", Path(r"D:\Learn\Software\Anaconda3\envs")):
        candidate = folder / ENV_NAME / "python.exe"
        if candidate.is_file():
            return candidate.resolve()
    return current


def main():
    os.chdir(ROOT)
    python = project_python()
    if python != Path(sys.executable).resolve():
        return subprocess.call([str(python), str(ROOT / "start.py")])

    sys.dont_write_bytecode = True
    dependencies = ROOT / ".runtime-deps"
    if dependencies.is_dir():
        sys.path.insert(0, str(dependencies))

    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8001)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
