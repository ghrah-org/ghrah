# SPDX-License-Identifier: Apache-2.0
"""Linux 开发工具包的用户入口。标准库和随包的 platformdirs 足以开始安装。"""

import argparse
import fcntl
import hashlib
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from platformdirs import PlatformDirs

# 与 Linux 构建工作流使用相同的工具版本。只解出指定的可执行文件。
TOOLS = {
    "uv": (
        "https://files.pythonhosted.org/packages/98/42/8826fee580a06e9f8dff54ea832cd742f802f1d0e8e8472b3326b2b487ef/uv-0.13.13-py3-none-manylinux2014_x86_64.manylinux_2_17_x86_64.whl",
        "282acd989aab172885143c209d8ecf3b5cce1d38a8756f243567853039f26dde",
        "uv-0.13.13.data/scripts/uv",
    ),
    "node": (
        "https://nodejs.org/dist/v26.13.0/node-v26.13.0-linux-x64.tar.xz",
        "d28a96af6c38596f6d9d97c0ee531c13d238d757742387d1928de822d959e997",
        "node-v26.13.0-linux-x64/bin/node",
    ),
    "pnpm": (
        "https://registry.npmjs.org/@pnpm/exe.linux-x64/-/exe.linux-x64-12.28.0.tgz",
        "8734f451508621cbcdfb5fe408b2e6057574394f3102d5bbc02184658afe2878a8b5605422fc6d2cbc5eb99fa5435441741c647859f50d84b144847707f3eb26",
        "package/pnpm",
    ),
    "lxc-exec": (
        "https://github.com/microsoft/mxc/releases/download/v1.3.0/mxc-release-binaries.zip",
        "229db137ec54987938974f287680d406e8e0e76633141b220847ee4e1961c596",
        "x64/lxc-exec",
    ),
}
MXC_SHA = "58f9477814526f002e99da1c3b6a4acd0b76305532c7ae4d8354fdcda9ad8ac8"
PYTHON = "3.15.2"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path, algorithm="sha256"):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, algorithm).hexdigest()


def fetch(name, cache):
    url, expected, _ = TOOLS[name]
    archive = cache / expected
    algorithm = "sha512" if len(expected) == 128 else "sha256"
    if archive.is_file() and digest(archive, algorithm) == expected:
        return archive
    print(f"下载工具 {name}", flush=True)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        part = Path(tmp) / "download"
        subprocess.run(
            [
                "curl",
                "-q",
                "-fsSL",
                "--proto",
                "=https",
                "--retry",
                "3",
                "--connect-timeout",
                "20",
                "--max-time",
                "600",
                "-o",
                part,
                url,
            ],
            check=True,
        )
        require(digest(part, algorithm) == expected, f"工具归档摘要不符 {name}")
        part.replace(archive)
    return archive


def executable(name, cache, binary):
    archive = fetch(name, cache)
    member = TOOLS[name][2]
    with tempfile.TemporaryDirectory(dir=binary) as tmp:
        part = Path(tmp) / name
        with part.open("xb") as output:
            if name in {"uv", "lxc-exec"}:
                with zipfile.ZipFile(archive) as z, z.open(member) as stream:
                    shutil.copyfileobj(stream, output)
            else:
                with tarfile.open(archive) as tar:
                    info = tar.getmember(member)
                    require(info.isfile(), f"工具归档成员无效 {member}")
                    with tar.extractfile(info) as stream:
                        shutil.copyfileobj(stream, output)
        if name == "lxc-exec":
            require(digest(part) == MXC_SHA, "MXC 执行器摘要不符")
        part.chmod(0o755)
        part.replace(binary / name)
    print(f"工具已核验 {name}", flush=True)


def directory(path):
    require(path.is_absolute() and ".." not in path.parts, f"需要绝对路径 {path}")
    for part in (*reversed(path.parents), path):
        require(not part.is_symlink(), f"拒绝重定向目录 {part}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def install_python(binary, downloads, run_env):
    executable("uv", downloads, binary)
    uv = binary / "uv"
    subprocess.run(
        [uv, "python", "install", "--no-bin", PYTHON], env=run_env, check=True
    )
    python = subprocess.check_output(
        [uv, "python", "find", "--managed-python", PYTHON], env=run_env, text=True
    ).strip()
    return Path(python)


def verify_payload(archive, payload):
    """拒绝复用与引导包不同的依赖锁、工具或额外 wheel。"""
    with zipfile.ZipFile(archive) as z:
        expected = {
            name.removeprefix("payload/")
            for name in z.namelist()
            if name.startswith("payload/") and name.count("/") == 1
        }
        actual = {p.name for p in payload.iterdir() if p.name != "builder"}
        require(actual == expected, "开发工具文件集合已变化")
        for name in expected:
            path = payload / name
            require(
                not path.is_symlink()
                and path.is_file()
                and digest(path)
                == hashlib.sha256(z.read("payload/" + name)).hexdigest(),
                f"开发工具内容已变化 {name}",
            )


def verify_author(payload, tools):
    """对照来自 Core 的回执核对已安装的静态模块。"""
    path = payload / "ability-format.json"
    if path.exists():
        record = json.loads(path.read_bytes())
    elif (payload / "toolchain.json").exists():
        record = json.loads((payload / "toolchain.json").read_bytes())["ability_format"]
    else:
        return
    site = tools / "lib/python3.15/site-packages"
    require(
        (
            site / f"ghrah_ability_format-{record['version']}.dist-info/METADATA"
        ).is_file(),
        "缺少配套作者规则",
    )
    for name, sha in record["source_files"].items():
        require(
            digest(site / "ghrah_ability_format" / name) == sha,
            f"已安装的作者规则不符 {name}",
        )


def prepare(archive, root, cache):
    binary = directory(root / "bin")
    process = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "HOME",
            "LANG",
            "LC_ALL",
            "PATH",
            "HTTPS_PROXY",
            "HTTP_PROXY",
            "NO_PROXY",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "UV_OFFLINE",
        }
    }
    process.update(
        PATH=str(binary) + os.pathsep + os.defpath,
        UV_NO_CONFIG="1",
        UV_PYTHON_INSTALL_DIR=str(directory(root / "python")),
        UV_CACHE_DIR=str(directory(cache / "uv")),
        UV_HTTP_TIMEOUT="180",
    )
    payload = root / "payload"
    if not payload.exists():
        with (
            tempfile.TemporaryDirectory(dir=root) as tmp,
            zipfile.ZipFile(archive) as z,
        ):
            for member in z.namelist():
                if member.startswith("payload/"):
                    z.extract(member, tmp)
            (Path(tmp) / "payload").rename(payload)
    verify_payload(archive, payload)
    if not (root / "ready").exists():
        downloads = directory(cache / "downloads")
        with ThreadPoolExecutor(max_workers=4) as pool:
            interpreter = pool.submit(install_python, binary, downloads, process)
            binaries = [
                pool.submit(executable, name, downloads, binary)
                for name in TOOLS
                if name != "uv"
            ]
            python = interpreter.result()
            for future in binaries:
                future.result()
        uv = binary / "uv"
        tools = root / "tools"
        if not (tools / "pyvenv.cfg").exists():
            subprocess.run(
                [uv, "venv", "--python", python, tools], env=process, check=True
            )
        for action, options in (
            ("install", ["--require-hashes", "-r", payload / "requirements.txt"]),
            ("install", ["--no-deps", *sorted(payload.glob("*.whl"))]),
            ("check", []),
        ):
            subprocess.run(
                [uv, "pip", action, "--python", tools / "bin/python", *options],
                env=process,
                check=True,
            )
    verify_author(payload, root / "tools")
    if not (root / "ready").exists():
        (root / "ready").touch()
    return root / "tools/bin/ghrah", binary, payload / "builder"


def launcher(cli, binary):
    return (
        "#!/bin/sh\n"
        f'export PATH={shlex.quote(str(binary))}:"$PATH"\n'
        f'if [ "${{1-}}" = ability ]; then exec {shlex.quote(str(cli))} "$@"; fi\n'
        f'exec {shlex.quote(str(cli))} env "$@"\n'
    )


def check_launcher(path, content):
    require(
        not path.is_symlink()
        and (
            not path.exists()
            or (
                path.is_file()
                and os.access(path, os.X_OK)
                and path.read_bytes() == content.encode()
            )
        ),
        f"已有其他入口，未覆盖 {path}",
    )


def setup(archive, *, tools_only=False):
    require(
        sys.platform == "linux"
        and platform.machine() == "x86_64"
        and platform.libc_ver()[0] == "glibc",
        "当前只支持 Linux x86_64 GNU",
    )
    for program in ("git", "curl", "gpg", "bwrap"):
        require(shutil.which(program, path=os.defpath), f"请先安装宿主工具 {program}")
    dirs = PlatformDirs("ghrah", appauthor=False, roaming=False, opinion=True)
    key = digest(archive)
    base = dirs.user_data_path / "devkits" / key
    link = Path.home() / ".local/bin/ghrah-dev"
    content = launcher(base / "tools/bin/ghrah", base / "bin")
    check_launcher(link, content)
    directory(base)
    fd = os.open(base, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cli, binary, builder = prepare(
            archive, base, directory(dirs.user_cache_path / "devkit")
        )
        if tools_only:
            subprocess.run([cli, "ability", "--help"], check=True)
        else:
            print(
                "初始化独立开发桌面，首次运行将从 GitHub 验签并构建本地源", flush=True
            )
            env = dict(os.environ, PATH=str(binary) + os.pathsep + os.defpath)
            subprocess.run(
                [cli, "env", "init", "--from-github", "--builder", builder],
                check=True,
                env=env,
            )
        directory(link.parent)
        check_launcher(link, content)
        if not link.exists():
            with tempfile.TemporaryDirectory(dir=link.parent) as tmp:
                staged = Path(tmp) / "ghrah-dev"
                staged.write_text(content, encoding="utf-8")
                staged.chmod(0o755)
                os.link(staged, link)
    finally:
        os.close(fd)
    print(f"已安装 {link}")
    if str(link.parent) not in os.get_exec_path():
        print('当前 PATH 缺少用户命令目录，可执行 export PATH="$HOME/.local/bin:$PATH"')
    print("执行 ghrah-dev ability --help 查看作者命令。")
    if not tools_only:
        print("执行 ghrah-dev start 启动桌面，在组件仓执行 ghrah-dev deploy 升级。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tools-only", action="store_true", help="只安装开发工具，不创建桌面或获取源码"
    )
    args = parser.parse_args()
    try:
        setup(Path(sys.argv[0]).resolve(strict=True), tools_only=args.tools_only)
    except (
        OSError,
        ValueError,
        subprocess.CalledProcessError,
        zipfile.BadZipFile,
        tarfile.TarError,
    ) as exc:
        sys.exit(f"开发环境初始化失败，可修复后用同一引导包重试。{exc}")
