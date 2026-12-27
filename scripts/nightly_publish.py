"""只将同仓主线通过验收的一批原件发布到独立 Nightly 标签。"""

import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from scripts import nightly_release as media
from scripts import release
from scripts.build import read, require, sha
from scripts.nightly_release import REPO

API = f"repos/{REPO}"


def authorize(mode):
    require(
        (mode == "draft" and os.getenv("NIGHTLY_DRAFT_ENABLED") == "true")
        or (mode == "public" and os.getenv("NIGHTLY_PUBLISH_ENABLED") == "true"),
        "本次分发模式未授权",
    )


def upstream(inputs):
    run_id, attempt = inputs["run_id"], inputs["attempt"]
    require(
        re.fullmatch(r"[1-9][0-9]*", run_id)
        and re.fullmatch(r"[1-9][0-9]*", attempt)
        and media.SHA.fullmatch(inputs["commit"]),
        "无效的上游标识",
    )
    workflow = release.api(f"{API}/actions/workflows/nightly.yml")
    # 上游最后一步发起调度，此时 GitHub 可能尚未写入最终结论。
    deadline = time.monotonic() + 120
    while True:
        run = release.api(f"{API}/actions/runs/{run_id}")
        require(
            str(run["id"]) == run_id
            and str(run["run_attempt"]) == attempt
            and run["head_sha"] == inputs["commit"]
            and run["workflow_id"] == workflow["id"],
            "上游已重跑或与交接批次不符",
        )
        if run["status"] == "completed":
            media.check_run(run, workflow["id"])
            return run
        require(time.monotonic() < deadline, "等待上游完成超时")
        time.sleep(3)


def download(run, label, dest):
    name = f"nightly-{label}-{run['id']}-{run['run_attempt']}"
    subprocess.run(
        [
            "gh",
            "run",
            "download",
            str(run["id"]),
            "--repo",
            REPO,
            "--name",
            name,
            "--dir",
            dest,
        ],
        check=True,
    )


def receipt(run, label, filename, root):
    path = root / ("receipt-" + label)
    download(run, label, path)
    require(
        list(path.iterdir()) == [path / filename]
        and (path / filename).is_file()
        and not (path / filename).is_symlink(),
        "验收回执文件集合不符",
    )
    (path / filename).rename(root / filename)


def list_releases():
    pages = release.api(f"{API}/releases?per_page=100", "--paginate", "--slurp")
    return [r for page in pages for r in page]


def check_tag(tag, commit, *, published):
    ref = f"refs/tags/{tag}"
    refs = release.api(f"{API}/git/matching-refs/tags/{tag}")
    matches = [entry for entry in refs if entry["ref"] == ref]
    if published:
        require(
            len(matches) == 1 and matches[0]["object"]["sha"] == commit,
            "公开标签未指向上游发行提交",
        )
    else:
        require(not matches, "标签已被占用，禁止覆盖")


def verify_release(
    item, tag, commit, title, body, folder, expected, *, draft, complete=True
):
    require(
        item["tag_name"] == tag
        and item["draft"] is draft
        and item["prerelease"]
        and item["target_commitish"] == commit
        and item["name"] == title
        and item["body"].replace("\r\n", "\n") == body,
        "版本状态、提交或说明不符",
    )
    release.verify_remote_assets(expected, item["assets"], complete=complete)
    for asset in item["assets"]:
        require(
            asset["size"] == (folder / asset["name"]).stat().st_size, "远端附件大小不符"
        )


def verify_download(tag, expected):
    with tempfile.TemporaryDirectory() as temp:
        subprocess.run(
            ["gh", "release", "download", tag, "--repo", REPO, "--dir", temp],
            check=True,
        )
        require(
            {f.name: sha(f) for f in Path(temp).iterdir()} == expected,
            "附件下载校验失败",
        )


def publish(tag, linux, folder, expected):
    authorize(linux["publish_mode"])
    commit = linux["commit"]
    releases = list_releases()
    matches = [r for r in releases if r["tag_name"] == tag]
    require(len(matches) <= 1, "存在重名的 Nightly 版本")
    existing = matches[0] if matches else None
    if linux["publish_mode"] == "draft":
        require(not existing or existing["draft"], "草稿批次已有公开版本")
    previous = media.previous_release(releases, tag)
    title, body = media.notes(tag, linux, expected, previous)
    check_tag(tag, commit, published=bool(existing and not existing["draft"]))
    if not existing:
        existing = release.api(
            f"{API}/releases",
            "-f",
            f"tag_name={tag}",
            "-f",
            f"target_commitish={commit}",
            "-F",
            "draft=true",
            "-F",
            "prerelease=true",
            "-f",
            "make_latest=false",
            "-f",
            f"name={title}",
            "-f",
            "body=" + body,
        )
    endpoint = f"{API}/releases/{existing['id']}"

    def check(item, *, draft, complete=True):
        verify_release(
            item,
            tag,
            commit,
            title,
            body,
            folder,
            expected,
            draft=draft,
            complete=complete,
        )

    if existing["draft"]:
        check(existing, draft=True, complete=False)
        present = {asset["name"] for asset in existing["assets"]}
        missing = [folder / name for name in sorted(expected.keys() - present)]
        if missing:
            subprocess.run(
                ["gh", "release", "upload", tag, *missing, "--repo", REPO], check=True
            )
        draft = release.api(endpoint)
        check(draft, draft=True)
        if linux["publish_mode"] == "draft":
            verify_download(tag, expected)
            check(release.api(endpoint), draft=True)
            check_tag(tag, commit, published=False)
            return draft
        require(linux["publish_mode"] == "public", "未授权公开")
        # 写入前再次检查旧批迟到、标签抢占和上游重跑。
        media.previous_release(list_releases(), tag)
        check_tag(tag, commit, published=False)
        run = release.api(f"{API}/actions/runs/{linux['run_id']}")
        require(
            str(run["run_attempt"]) == linux["attempt"]
            and run["conclusion"] == "success"
            and run["head_sha"] == commit,
            "发布前上游状态已变化",
        )
        authorize("public")
        release.api(
            endpoint,
            "--method",
            "PATCH",
            "-F",
            "draft=false",
            "-F",
            "prerelease=true",
            "-f",
            "make_latest=false",
        )
    result = release.api(endpoint)
    check(result, draft=False)
    check_tag(tag, commit, published=True)
    verify_download(tag, expected)
    return result


def collect(run, root):
    """交接件清理后重试时，可从同批完整附件回读，仍以两份原回执核验。"""
    tag, linux, digests = media.verify_receipts(run, root)
    complete = [
        item
        for item in list_releases()
        if item["tag_name"] == tag
        and item["draft"] == (linux["publish_mode"] == "draft")
        and len(item["assets"]) == 2 * len(digests)
    ]
    if complete:
        check_tag(tag, linux["commit"], published=not complete[0]["draft"])
        dest = root / "published"
        dest.mkdir()
        subprocess.run(
            ["gh", "release", "download", tag, "--repo", REPO, "--dir", dest],
            check=True,
        )
        for name in digests:
            require(
                (dest / name).is_file() and not (dest / name).is_symlink(),
                "缺少同批原件",
            )
            platform = root / ("windows" if name == media.WINDOWS else "linux")
            platform.mkdir(exist_ok=True)
            shutil.move(dest / name, platform / name)
    else:
        for platform in ("linux", "windows"):
            download(run, "media-" + platform, root / platform)


def main():
    require(
        os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch"
        and os.environ["GITHUB_REPOSITORY"] == REPO
        and os.environ["GITHUB_REF"] == "refs/heads/main",
        "未授权的发布入口",
    )
    inputs = read(Path(os.environ["GITHUB_EVENT_PATH"]))["inputs"]
    authorize(inputs["mode"])
    run = upstream(inputs)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        receipt(run, "linux", "nightly.json", root)
        batch = read(root / "nightly.json")
        media.check_receipt(run, batch)
        require(batch["publish_mode"] == inputs["mode"], "分发模式与冻结回执不符")
        receipt(run, "windows", "windows.json", root)
        collect(run, root)
        out = root / "assets"
        tag, linux, expected = media.prepare(run, root, out)
        result = publish(tag, linux, out, expected)
        status = "草稿已验收" if result["draft"] else "预发布已核对下载"
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
            print(f"### {status} · [{tag}]({result['html_url']})\n", file=summary)
            print(
                f"上游运行 {linux['run_id']}.{linux['attempt']} · {linux['commit']}\n",
                file=summary,
            )
            for name, digest in sorted(expected.items()):
                print(f"- {name} · `{digest}`", file=summary)
        print(status, result["html_url"])


if __name__ == "__main__":
    main()
