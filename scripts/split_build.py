"""在同一批次内从独立签名提交构建 Linux 主版，禁止读取未选中的工作树。"""

import json
import os
import platform
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import tomllib

from scripts import ability_tools, build, windows
from scripts import nightly_history as history
from scripts.build import ROOT, TARGET, read, require, run, sha, write

LOCK = ROOT / ".github/nightly.toml"
LAYOUT = ROOT / "locks/nightly/packages.toml"
MEMBERS = LAYOUT.with_name("distribution-lock.json")
REQUIREMENTS = LAYOUT.with_name("runtime-requirements.txt")
BASELINE = LAYOUT.with_name("r31.toml")
LOCKS = (LOCK, BASELINE, LAYOUT, MEMBERS, REQUIREMENTS, build.WHEELS, windows.WHEELS)
ADMIN = {"mei", "ghrah-toolchain"}


def service_actions(work, package, service, scheme):
    """按本批实际制品的服务声明判断可用动作。"""
    root = work / "parts" / package / "packages" / package / "data"
    definition = tomllib.loads((root / "services" / f"{service}.toml").read_text())
    require(definition["id"] == service, "候选服务身份不符")
    return set(definition["schemes"][scheme]["actions"])


def grant_directory_picker(work, config):
    """只给有工作区切换入口的 Subject 提供目录选择，不授予文件访问。"""
    if config.get("personal_directory_picker") is not True:
        return
    actions = service_actions(work, "ghrah-subject", "subject", "project")
    if not {"personal_chat_workspaces", "personal_chat_switch"} <= actions:
        return
    layout = work / "selection" / LAYOUT.name
    original = layout.read_text()
    expected = tomllib.loads(original)
    observer = expected["settings"]["observer"]
    if "desktop_directory_pickers" in observer:
        require(
            observer["desktop_directory_pickers"] == ["subject"],
            "目录选择声明与候选不符",
        )
        return
    observer["desktop_directory_pickers"] = ["subject"]
    header = "[settings.observer]\n"
    updated = original.replace(
        header, header + 'desktop_directory_pickers = ["subject"]\n', 1
    )
    require(tomllib.loads(updated) == expected, "无法定位 Observer 目录选择声明")
    layout.write_text(updated)


def grant_personal_skill(work, config):
    """只对具备私聊发送和能力成员管理的组合增加服务间授权，历史重建保持原布局。"""
    if config.get("personal_skill_import") is not True:
        return

    required = {
        "personal_chat_send",
        "project_agent_ability_list",
        "project_agent_ability_update_members",
    }
    if not required <= service_actions(work, "ghrah-subject", "subject", "project"):
        return
    imports = ["import_begin", "import_append", "import_finish", "import_abort"]
    require(
        set(imports)
        <= service_actions(work, "ghrah-core", "core-abilities", "ability"),
        "默认助手缺少 Core 的完整 Skill 导入能力",
    )
    layout = work / "selection" / LAYOUT.name
    original = layout.read_text()
    access = tomllib.loads(original)["access"]
    granted = {
        action
        for rule in access
        if rule["subject"] == "subject" and rule["resource"] == "core-abilities"
        for action in rule["actions"]
    }
    missing = [action for action in imports if action not in granted]
    if missing:
        layout.write_text(
            original
            + '\n[[access]]\nsubject = "subject"\nresource = "core-abilities"\n'
            f"actions = {json.dumps(missing)}\n"
            'reason = "默认助手导入随包会议 Skill"\n'
        )


def validate(config, *, layout=None, members_lock=None):
    """每个成员必须恰有一份独立仓配方，并在组合锁中有对应的归档。"""
    recipes = config["recipes"]
    require(
        recipes.keys() | ADMIN == config["sources"].keys()
        and not ADMIN.intersection(recipes)
        and "ghrah-observer" in recipes,
        "源码仓与配方归属不符",
    )
    members = build.declaration(layout or LAYOUT, config)
    members_lock = members_lock or MEMBERS
    owners = [name for packages in recipes.values() for name in packages]
    pins = read(members_lock)["members"]
    require(
        sha(members_lock) == config["members_sha256"]
        and len(owners) == len(members) == len(pins)
        and set(owners) == members == {p["id"] for p in pins}
        and all(p["target"] == TARGET for p in pins),
        "成员重复、缺件或组合锁不符",
    )
    for packages in recipes.values():
        for path in packages.values():
            require(
                path and not Path(path).is_absolute() and ".." not in Path(path).parts,
                "配方路径须在独立仓内",
            )


def sources(work, config, local):
    for name, commit in config["sources"].items():
        dest = work / name
        if local:
            build.checkout(Path(local) / name, dest, commit)
        else:
            run("git", "init", "-q", dest)
            run(
                "git",
                "fetch",
                "--depth=1",
                "--no-tags",
                f"https://github.com/ghrah-org/{name}.git",
                commit,
                cwd=dest,
            )
            run("git", "checkout", "--detach", commit, cwd=dest)
            run("git", "verify-commit", commit, cwd=dest)
            clean(dest, commit)


def clean(repo, commit):
    require(
        build.output("git", "rev-parse", "HEAD", cwd=repo) == commit
        and not build.output("git", "status", "--porcelain", cwd=repo),
        f"源码检出或工作树不符 {repo.name}",
    )


def bootstrap(work, config, tools):
    """先由 uv 制作 mei 与工具链，再使用这两个 wheel 离线装配。"""
    chain = work / "ghrah-toolchain"
    tools.mkdir()
    python = work / "env/bin/python"
    run("uv", "venv", "--python", sys.executable, python.parent.parent)

    def wheel(name, pin):
        repo = work / name
        run(
            "uv",
            "build",
            "--no-sources",
            "--python",
            sys.executable,
            "--wheel",
            "--out-dir",
            tools,
            "--build-constraints",
            repo / "uv-build-constraints.txt",
            ".",
            cwd=repo,
        )
        (file,) = tools.glob(name.replace("-", "_") + "-*.whl")
        if config["sources"][name] == config["baseline_sources"][name]:
            require(sha(file) == config["tools"][pin], f"工具归档不符 {name}")
        return {
            "commit": config["sources"][name],
            "wheel": file.name,
            "wheel_sha256": sha(file),
        }

    mei = wheel("mei", "mei_sha256")
    (chain / "wheelhouse").mkdir(exist_ok=True)
    shutil.copyfile(tools / mei["wheel"], chain / "wheelhouse" / mei["wheel"])
    author = ability_tools.stage(
        chain, work / "ghrah-core", tools, commit=config["sources"]["ghrah-core"]
    )
    if author:
        name = author["ability_format"]["wheel"]
        shutil.copyfile(tools / name, chain / "wheelhouse" / name)
    requirements = tools / "requirements.txt"
    run(
        "uv",
        "export",
        "--locked",
        "--no-header",
        "--quiet",
        "--python",
        sys.executable,
        "--no-dev",
        "--no-emit-project",
        "--no-emit-package",
        "mei",
        *ability_tools.EXCLUDE,
        "-o",
        requirements,
        cwd=chain,
    )
    tool = wheel("ghrah-toolchain", "toolchain_sha256")
    write(
        tools / "toolchain.json",
        dict(
            tool,
            mei=mei,
            **author,
            lock_sha256=sha(chain / "uv.lock"),
            requirements_sha256=sha(requirements),
            uv=build.output("uv", "--version"),
            python=platform.python_version(),
        ),
    )
    run(
        "uv",
        "pip",
        "install",
        "--python",
        python,
        "--require-hashes",
        "-r",
        requirements,
    )
    run(
        "uv",
        "pip",
        "install",
        "--python",
        python,
        "--no-deps",
        *sorted(tools.glob("*.whl")),
    )
    run("uv", "pip", "check", "--python", python)
    manager = work / "ghrah-service-manager"
    run(
        python,
        "-B",
        manager / "tools/export_service_contract.py",
        "--out",
        work / "contract",
        "--mei",
        work / "mei",
        "--toolchain",
        chain,
        env=dict(os.environ, PYTHONPATH=str(manager / "src")),
    )
    return python


def verify_record(record, name, commit, expected):
    require(
        record["source_mode"] == "commit"
        and record["target"] == TARGET
        and set(record["sources"]) == {"main", "recipe"}
        and all(item["commit"] == commit for item in record["sources"].values())
        and set(record["archives"]) == {name},
        f"配方来源或提供方不符 {name}",
    )
    entry = record["archives"][name]
    require(
        expected is None or entry["sha256"] == expected,
        f"独立包与已验收摘要不符 {name}",
    )
    return entry


def verify_part(dest, name, commit, expected):
    entry = verify_record(read(dest / "build.json"), name, commit, expected)
    file = dest / "archives" / entry["file"]
    require(
        file.name == entry["file"]
        and not file.is_symlink()
        and file.stat().st_size == entry["size"]
        and sha(file) == entry["sha256"],
        f"独立包与已验收摘要不符 {name}",
    )
    return entry


def packages(work, config, wheels, ledger, *, distribution=None):
    # 本地建源按验签后的发行仓读取全部构建输入，跳过原生宿主。
    repo_root = distribution or ROOT
    layout_file = repo_root / LAYOUT.relative_to(ROOT)
    members_file = repo_root / MEMBERS.relative_to(ROOT)
    requirements = repo_root / REQUIREMENTS.relative_to(ROOT)
    wheel_lock = repo_root / build.WHEELS.relative_to(ROOT)
    require(
        platform.python_version() == config["python"]
        and f"{sys.platform}-{platform.machine()}" == TARGET,
        "需要锁定的 Linux Python",
    )
    os.environ.update(
        UV_OFFLINE="1",
        UV_PYTHON_DOWNLOADS="never",
        UV_PYTHON=config["python"],
        SOURCE_DATE_EPOCH="315532800",
        MEI_HOME=str(work / "mei-home"),
    )
    out = work / "candidate"
    out.mkdir()
    build.copy_wheels(wheels, out / "wheels", lock=wheel_lock)
    python = bootstrap(work, config, out / "tools")
    receipts = out / "receipts"
    receipts.mkdir()
    pins = {p["id"]: p["sha256"] for p in read(members_file)["members"]}
    wheels = []
    for repo, recipes in config["recipes"].items():
        for name, recipe in recipes.items():
            dest = work / "parts" / name
            path = (work / repo / recipe).resolve(strict=True)
            require(path.is_relative_to(work / repo), "配方越出仓库")
            run(
                python,
                "-I",
                "-B",
                "-m",
                "mei",
                "recipe",
                "build",
                path,
                "--target",
                TARGET,
                "--out",
                dest,
                cwd=work,
            )
            verify_part(
                dest,
                name,
                config["sources"][repo],
                pins[name]
                if config["sources"][repo] == config["baseline_sources"][repo]
                else None,
            )
            shutil.copyfile(dest / "build.json", receipts / f"{name}.json")
            wheels.extend((dest / "packages" / name / "data").rglob("*.whl"))
    author = read(out / "tools/toolchain.json").get("ability_format")
    if author:
        (core,) = [p for p in wheels if p.name.startswith("ghrah_core-")]
        ability_tools.check_rules(core, author, core=True)
    for repo, commit in config["sources"].items():
        clean(work / repo, commit)
    selection = work / "selection"
    selection.mkdir()
    shutil.copyfile(layout_file, selection / LAYOUT.name)
    write(selection / "origin.json", {"target": TARGET, "sources": config["sources"]})
    grant_personal_skill(work, config)
    grant_directory_picker(work, config)
    revisions = history.admin_revisions(work, config, ledger)
    write(work / "admin.json", revisions)
    run(
        python,
        "-I",
        "-B",
        ROOT / "scripts/package_tools.py",
        work,
        repo_root / LOCK.relative_to(ROOT),
    )
    members = build.check_index(selection / "index", set(pins))
    for item in members:
        history.remember(ledger, item["id"], item)
    digests = {item["id"]: item["sha256"] for item in members}
    layout = sha(selection / LAYOUT.name)
    revision = config["revision"]
    if digests != pins or layout != config["layout_sha256"]:
        revision = history.allocate(
            ledger, "ghrah", [digests, layout, sha(requirements)], config["serial"]
        )
    build.lock_dependencies(work, sorted(wheels), out / "wheels")
    require(
        sha(selection / REQUIREMENTS.name) == sha(requirements), "运行依赖解算与锁不符"
    )
    run(
        python,
        "-I",
        "-B",
        work / "ghrah-observer/ghrah-observer-tauri/packaging/prepare_release.py",
        "assemble",
        "--source",
        selection,
        "--out",
        out / "runtime",
        "--revision",
        str(revision),
    )
    (out / "locks").mkdir()
    write(
        out / "locks/snapshot.json",
        {
            "sources": config["sources"],
            "admin_revisions": revisions,
            "revision": revision,
        },
    )
    for original in LOCKS:
        lock = repo_root / original.relative_to(ROOT)
        shutil.copyfile(lock, out / "locks" / lock.name)
    tools_used = ("uv", "node", "pnpm")
    if distribution is None:
        tools_used += ("rustc", "cargo")
    write(
        out / "candidate.json",
        {
            "kind": "ghrah-split-build",
            "schema": 1,
            "profile": read(out / "runtime/release/runtime-plan.json")["assembly"][
                "profile"
            ],
            "distribution": {
                "commit": build.output("git", "rev-parse", "HEAD", cwd=repo_root),
                "dirty": bool(
                    build.output("git", "status", "--porcelain", cwd=repo_root)
                ),
            },
            "sources": config["sources"],
            "versions": {t: build.output(t, "--version") for t in tools_used},
            "files": {
                str(p.relative_to(out)): {"sha256": sha(p), "size": p.stat().st_size}
                for p in out.rglob("*")
                if p.is_file()
            },
        },
    )

    return revision


def linux(work, config, version):
    os.environ["UV_OFFLINE"] = "1"
    repo = work / "ghrah-observer"
    out = work / "candidate"
    clean(repo, config["sources"][repo.name])
    build.export_desktop(
        work,
        repo,
        Path(sys.executable),
        config["sources"][repo.name],
        version,
        package_revision=config["serial"],
    )
    # 程序目录只读复用，独立的临时用户目录隔离安装和首聊。
    with tempfile.TemporaryDirectory(dir=work, prefix="test-") as temp:
        verify_installation(repo, out, dict(os.environ, TMPDIR=temp))


def verify_installation(repo, out, env):
    run(
        out / TARGET / "portable/bin/python",
        "-I",
        "-B",
        ROOT / "tests/verify_candidate.py",
        out,
        env=env,
    )
    # 从已交付的 DEB 复装，另两种包已在封装时与同一棵文件树逐项比较。
    (deb,) = (out / TARGET).glob("*.deb")
    dest = Path(env["TMPDIR"]) / "installed"
    build.linux_packages.unpack(deb, dest)
    program = dest / build.linux_packages.APP
    build.linux_packages.check_tree(program, installed=True)
    run(sys.executable, "-I", "-B", ROOT / "tests/verify_linux.py", program, env=env)
    run(
        "uv",
        "run",
        "--no-project",
        "--python",
        sys.executable,
        "--with",
        "pytest==9.2.0",
        "python",
        "-B",
        "-m",
        "pytest",
        "--noconftest",
        "-c",
        os.devnull,
        "-q",
        repo / "ghrah-observer-tauri/tests/test_desktop_update.py",
        env=env,
    )
    run(
        sys.executable,
        "-I",
        "-B",
        ROOT / "tests/verify_nightly_chat.py",
        program,
        env=env,
    )


def fetch_wheels(lock, wheelhouse, *, workers=1):
    """仅托管机器联网预热。依赖以发行仓文件名和摘要为准。"""

    def fetch(row):
        digest, relative = row.split()
        dest = wheelhouse / relative
        require(dest.resolve().is_relative_to(wheelhouse.resolve()), "依赖路径越界")
        dest.parent.mkdir(parents=True, exist_ok=True)
        file = dest.name
        name, version, _ = file.split("-", 2)
        info = json.loads(
            build.output(
                "curl",
                "-fsS",
                "--retry",
                "3",
                "--max-time",
                "60",
                f"https://pypi.org/pypi/{name}/{version}/json",
            )
        )
        (url,) = (
            item["url"]
            for item in info["urls"]
            if item["filename"] == file and item["digests"]["sha256"] == digest
        )
        require(
            url.startswith("https://files.pythonhosted.org/")
            and Path(file).name == file,
            "wheel 下载来源不符",
        )
        run(
            "curl",
            "-fsS",
            "--retry",
            "3",
            "--max-time",
            "90",
            url,
            "-o",
            dest,
        )
        require(sha(dest) == digest, f"wheel 摘要不符 {file}")

    rows = lock.read_text().splitlines()
    paths = [row.split()[1] for row in rows]
    require(len(set(paths)) == len(paths), "wheel 锁包含重复路径")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(fetch, rows))


def warm(work, *, wheel_lock=None, desktop=True):
    fetch_wheels(
        wheel_lock or build.WHEELS, work / "wheels", workers=1 if desktop else 6
    )
    env = work / "warm"
    run("uv", "venv", "--python", sys.executable, env)
    for path in sorted(work.glob("*/uv-build-constraints.txt")) + sorted(
        work.glob("*/*/uv-build-constraints.txt")
    ):
        run("uv", "pip", "install", "--python", env / "bin/python", "-r", path)
    chain = work / "ghrah-toolchain"
    deps = work / "deps.txt"
    run(
        "uv",
        "export",
        "--frozen",
        "--no-header",
        "--quiet",
        "--no-dev",
        "--no-emit-project",
        "--no-emit-package",
        "mei",
        *ability_tools.EXCLUDE,
        "-o",
        deps,
        cwd=chain,
    )
    run(
        "uv",
        "pip",
        "install",
        "--python",
        env / "bin/python",
        "--require-hashes",
        "-r",
        deps,
    )
    run(
        "uv",
        "run",
        "--no-project",
        "--python",
        sys.executable,
        "--with",
        "pytest==9.2.0",
        "python",
        "-m",
        "pytest",
        "--version",
    )
    for folder in (
        "ghrah-agent/web",
        "ghrah-core/web",
        "ghrah-agentconf-client/web",
        "ghrah-observer/ghrah-observer-web",
    ):
        run(
            "pnpm",
            "install",
            "--frozen-lockfile",
            "--ignore-scripts",
            cwd=work / folder,
        )
    if desktop:
        run(
            "cargo",
            "fetch",
            "--locked",
            cwd=work / "ghrah-observer/ghrah-observer-tauri",
        )
