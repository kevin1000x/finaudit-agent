"""组装推给 HF Space 的载荷，并在推之前把它扫一遍。

## 为什么要有这个脚本（`N-66` 收口时的两次事故）

2026-09-08 第一次推 Space，载荷是手工 `cp -r` 拼的。两件事因此出错：

1. **`src/finaudit_semantic_layer.egg-info/` 混了进去。**
   `.dockerignore` 里明明写着 `*.egg-info/` —— 但 `.dockerignore` 管的是
   「进不进**镜像**」，管不到「进不进那个**公开仓库**」。**这是两件事**，
   而 `cp -r` 两个都不读。（`D-005` 修订一硬约束三。）
2. **层级拼错过一次。** `service/api.py` 从**自己的模块路径**推数据根
   （`src/service/api.py` → 三层 parent），所以 `src/` 那一层不能塌，
   `metrics/` 与 `data/` 必须是它的兄弟。
   拼错的表现**不是报错**，是覆盖面全 0、每个问题都拒答 —— 一个看起来
   「服务活着只是没数据」的现场。

## 目录清单只有一份

`COPY` 目录**从 `Dockerfile` 现读**，不在这里另抄一份。抄一份就有了第二份真相，
而「一道闸的作用集 ≠ 它自称管住的集合」这个形态（`N-42`）在本仓已经出现四次。

## 它不是提交链上的第八环

见 `scripts/check_gates.py` 的 `NOT_GATES`。它**会**在发现泄漏时退非零 ——
那是**推之前给人直接跑**的那一道。链上的判定点是
`tests/test_space_payload.py`（含把密钥、构建残留、塌掉的层级分别种进去看红的负控制），
而 pytest 已经是链的第一环。同一件事登记两遍，`check_gates` 会要求它再配一套
具名负控制与 CI 步骤，而那套东西已经以测试的形式存在了。

## 用法

    .venv/Scripts/python scripts/build_space_payload.py <输出目录>

请指定全新或空的输出目录，放在 Dockerfile 的 COPY 源目录之外。
退出码 0 表示已通过扫描。退出码 1 表示组装失败或发现不可公开内容。
"""

from __future__ import annotations

import re
import shutil
import sys
import unicodedata
from pathlib import Path

#: 反斜杠。写成常量是因为它出现在正则里，而正则里的反斜杠数量最容易在编辑时被改错。
BS = chr(92)

REPO_ROOT = Path(__file__).resolve().parent.parent

#: 构建残留。**显式剔除**，因为 `.dockerignore` 对上传这件事没有约束力。
CRUFT_DIRS = ("__pycache__", ".pytest_cache", ".venv", ".git")
CRUFT_SUFFIXES = (".pyc", ".pyo", ".pyd", ".egg-info", ".dist-info")

#: 载荷里必须存在的东西。**层级是承重的**，见抬头第 2 条。
SHAPE_REQUIRED = (
    "src/service/api.py",
    "src/semantic_layer/resolve.py",
    "metrics/_flags.yaml",
    "data/extracted",
)

#: 密钥形状。宁可误报 —— 误报的代价是我多看一眼，漏报的代价是永久泄漏。
KEY_SHAPES = re.compile(
    r"sk-[A-Za-z0-9]{10}|hf_[A-Za-z0-9]{20}|ghp_[A-Za-z0-9]{20}|github_pat_"
    r"|AKIA[0-9A-Z]{16}|xox[baprs]-|BEGIN [A-Z ]*PRIVATE KEY"
)
#: 形如 `token = "..."` 的赋值。环境变量**名**不算（那不是秘密）。
SECRET_ASSIGN = re.compile(
    r"(?i)(password|passwd|secret|api_key|apikey|token)\s*[:=]\s*[\"'][^\"']{8,}"
)
EMAIL = re.compile(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", re.I)
#: 白名单：文档里举例用的域名不算泄漏。
EMAIL_OK = re.compile(r"(?i)example\.|noreply|@param|@return")


def copy_targets(dockerfile: Path | None = None) -> list[str]:
    """`Dockerfile` 里 `COPY <src> <dst>` 的第一个参数。

    🔴 **这是清单的唯一来源。** 加一个目录只改 `Dockerfile` 一处；
    在这里再维护一份，两份就会在某次改动后不一致，而不一致的表现是
    「镜像里有、公开仓库里没有」或者反过来 —— 后者是泄漏。
    """
    text = (dockerfile or REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    out = []
    for line in text.splitlines():
        if line.startswith("COPY "):
            parts = line.split()
            if len(parts) >= 3:
                out.append(parts[1].rstrip("/"))
    return out


def _excluded(name: str) -> str | None:
    if name in CRUFT_DIRS or name.endswith(CRUFT_SUFFIXES):
        return "构建残留"
    name = name.casefold()
    if (name.endswith(".env") or name == "credentials"
            or name.startswith((".env.", ".credentials", "credentials."))):
        return "本地配置"
    return None


def _check_links(path: Path) -> None:
    # 先查父目录，避免解析 COPY 路径或输出路径时穿过中间的目录链接。
    for part in (*reversed(path.parents), path):
        if part.is_symlink():
            raise ValueError("路径含符号链接：" + str(part))


def _entries(directory: Path):
    """组装和复扫共用。遇到本地目录或链接时只返回该路径，不读取其内容。"""
    for path in sorted(directory.iterdir()):
        reason = _excluded(path.name)
        if path.is_symlink():
            yield path, "符号链接"
        elif reason:
            yield path, reason
        elif path.is_dir():
            yield from _entries(path)
        elif path.is_file():
            yield path, None
        else:
            yield path, "特殊文件"


def compose(dest: Path, repo_root: Path | None = None) -> list[Path]:
    """把载荷拼进 `dest`，返回实际写进去的文件清单。"""
    root = (repo_root or REPO_ROOT).absolute()
    dockerfile = root / "Dockerfile"
    _check_links(dockerfile)
    _check_links(dest.absolute())
    dest = dest.resolve()
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise ValueError("输出位置须为新目录或空目录：" + str(dest))

    # 在创建任何文件前检查整个清单。COPY 根路径本身同样受排除规则约束。
    manifest: list[Path] = []
    for target in copy_targets(dockerfile):
        rel = Path(target)
        if rel.anchor or not rel.parts or ".." in rel.parts or any(map(_excluded, rel.parts)):
            raise ValueError("COPY 源须为仓库内的可公开子目录：" + target)
        src = root / rel
        _check_links(src)
        if not src.is_dir():
            raise ValueError("Dockerfile 里的 COPY 源目录不存在：" + target)
        if dest.is_relative_to(src.resolve()):
            raise ValueError("输出目录不能在 COPY 范围内：" + target)
        for f, reason in _entries(src):
            if reason in ("符号链接", "特殊文件"):
                raise ValueError(reason + "不能打包：" + str(f.relative_to(root)))
            if not reason:
                manifest.append(f.relative_to(root))

    dest.mkdir(parents=True, exist_ok=True)
    for rel in manifest:
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, out)
    return manifest


def check_shape(dest: Path) -> list[str]:
    """层级对不对。拼错了不会报错，只会让整个服务安静地答不出东西。"""
    return [
        "载荷里缺 " + need + "（层级塌了？`src/` 那一层不能少）"
        for need in SHAPE_REQUIRED
        if not (dest / need).exists()
    ]


def sweep(dest: Path) -> list[str]:
    """检查路径和文件内容。返回发现（空 = 可以推）。

    ⚠️ 第 2 类查的是**本机用户名**，不是字面量 `C:/Users`：
    `extractor/export.py` 的注释里就写着 `file://C:/Users/.../`，
    那是在讲那条规则本身，不是泄漏。按用户名查才分得开。
    """
    findings: list[str] = []
    # ⚠️ 查的是**家目录路径**，不是裸用户名。首跑就证明了这个区别：
    #    `extractor/download.py` 里的 `github.com/kevin1000x/...` 是 GitHub 账号名，
    #    **本来就是公开的**，按裸用户名查会把它误报掉。泄漏的形状是「本机文件系统
    #    路径出现在产物里」，不是「这个人的名字出现过」。
    home = Path.home()
    username = (
        re.compile(
            # ⚠️ 字符类里要**两个**反斜杠：`[\/]` 会被读成「转义的斜杠」，
            #    反斜杠本身就没了 —— 那样 `C:\Users\Kevin` 反而匹配不上。
            "(?:[A-Za-z]:[" + BS + BS + "/]|/)(?:Users|home)[" + BS + BS + "/]"
            + re.escape(home.name),
            re.I,
        )
        if home.name
        else None
    )

    _check_links(dest.absolute())
    for f, reason in _entries(dest):
        rel = str(f.relative_to(dest))
        if reason:
            findings.append("[" + reason + "] " + rel)
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            findings.append("[无法读取文本] " + rel)
            continue
        if KEY_SHAPES.search(text):
            findings.append("[密钥形状] " + rel)
        if SECRET_ASSIGN.search(text):
            findings.append("[口令赋值] " + rel)
        if username and username.search(text):
            findings.append("[本机用户名] " + rel)
        for m in EMAIL.finditer(text):
            if not EMAIL_OK.search(m.group(0)):
                findings.append("[邮箱] " + rel + " → " + m.group(0))
        bad = [c for c in text if unicodedata.category(c) in ("Cc", "Cf") and c not in "\n\t"]
        if bad:
            findings.append("[控制字符] " + rel)

        # 只检查已读过的文件，另开一次遍历会绕过上面的链接检查。
        if f.suffix != ".yaml" or not f.is_relative_to(dest / "data"):
            continue
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("source_url:"):
                v = s[len("source_url:"):].strip()
                if v not in ("null", "~", "") and not v.startswith(("http://", "https://", "'http", '"http')):
                    findings.append("[source_url 非 http] " + str(f.relative_to(dest)) + " → " + v)
    return findings


#: 用法行。**从模块 docstring 现读**，不另抄一份（同 `COPY` 清单那条理由）。
USAGE = ".venv/Scripts/python scripts/build_space_payload.py <输出目录>"


def main(argv: list[str]) -> int:
    """🔴 **第一个位置参数是输出目录，所以不认的选项必须当场拒绝**（`N-88`）。

    2026-09-11 实地发生过一次：`python scripts/build_space_payload.py --help`
    —— 本脚本当时没有 `--help`，于是它把一整份 58 文件 / 830 KB 的载荷
    **写进了一个名叫 `--help` 的目录**，一声不吭，还被下一条提交带进了仓库
    （已删，`494d101`）。内容本身无害（那份载荷过了七类清扫），
    但形状正是本仓反复栽的那一种：**一个看起来完全正常的成功**
    —— 脚本打印了「可以推」，而人以为它在解释用法。

    ⇒ 不接 `argparse`：这个脚本只有一个位置参数，接一个框架是为一行判据
    引入一层。判据写死两条：参数个数不对、或者它以 `-` 开头 ⇒ 打印用法并退 2，
    **一个字节都不许写**。`--help` / `-h` 同样走这条路（退 0，它是正当请求）。
    """
    if len(argv) == 2 and argv[1] in ("-h", "--help"):
        print("用法：" + USAGE)
        print("请指定位于 COPY 源目录之外的新目录或空目录。")
        print("退出码 0 = 可以推；1 = 有发现，别推；2 = 参数不对，什么都没写。")
        return 0
    if len(argv) != 2 or argv[1].startswith("-"):
        print("用法：" + USAGE, file=sys.stderr)
        if len(argv) == 2:
            print(
                "🔴 拒绝把 " + argv[1] + " 当成输出目录 —— 它看起来是一个选项。"
                "本脚本的第一个位置参数就是输出目录，而 2026-09-11 它真的"
                "往一个名叫 `--help` 的目录里写了 58 个文件（`N-88`）。",
                file=sys.stderr,
            )
        return 2
    dest = Path(argv[1]).absolute()
    try:
        written = compose(dest)
        # compose 检查符号链接后才可规范化，后续扫描、计量都使用同一实际目录。
        dest = dest.resolve()
        problems = check_shape(dest) + sweep(dest)
    except (ValueError, OSError) as exc:
        print("载荷组装或检查失败：" + str(exc), file=sys.stderr)
        return 1

    print("载荷：" + str(dest))
    print("  " + str(len(written)) + " 个文件，"
          + str(sum(f.stat().st_size for f in dest.rglob("*") if f.is_file()) // 1024) + " KB")
    print("  COPY 清单（现读自 Dockerfile）：" + "、".join(copy_targets()))
    print("\n全文件清单 —— **逐条过目**，这份内容会公开：")
    for rel in written:
        print("  " + str(rel).replace("\\", "/"))

    if problems:
        print("\n🔴 " + str(len(problems)) + " 条发现，别推：")
        for p in problems:
            print("  " + p)
        return 1
    print("\n路径和内容检查通过，层级正确。可以推。")
    return 0


if __name__ == "__main__":  # pragma: no cover - 手工用
    sys.exit(main(sys.argv))
