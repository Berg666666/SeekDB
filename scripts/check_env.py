"""启动前环境自检：核心依赖缺失则退出，可选图片依赖缺失只警告。"""

import importlib.util
import sys

CORE_MODULES = (
    ("fastapi", "fastapi"),
    ("uvicorn", "uvicorn"),
    ("pymysql", "PyMySQL"),
    ("bcrypt", "bcrypt"),
    ("jinja2", "Jinja2"),
    ("multipart", "python-multipart"),
    ("itsdangerous", "itsdangerous"),
)
IMAGE_MODULES = (
    ("PIL", "Pillow"),
    ("torch", "torch"),
    ("transformers", "transformers"),
)


def _missing(modules):
    return [package for module, package in modules
            if importlib.util.find_spec(module) is None]


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    missing = _missing(CORE_MODULES)
    if missing:
        print("缺少核心依赖：" + " ".join(missing))
        print("请执行：.venv\\Scripts\\python.exe -m pip install -r requirements.txt")
        return 1
    missing_image = _missing(IMAGE_MODULES)
    if missing_image:
        print("提示：缺少图片检索依赖（" + " ".join(missing_image) + "）。"
              "文本检索与借阅可正常运行；如需封面图片检索请安装 requirements-image.txt。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
