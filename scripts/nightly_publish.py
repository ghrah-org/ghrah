"""只将同仓主线通过验收的一批原件发布到独立 Nightly 标签。"""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from scripts import nightly_release as media
from scripts import release
from scripts.build import read, require, sha
from scripts.nightly_release import REPO

API = f"repos/{REPO}"


def upstream(event):
    run = event["workflow_run"]
    workflow = release.api(f"{API}/actions/workflows/nightly.yml")
    media.check_run(run, workflow["id"])
    require(
        event["action"] == "completed" and event["repository"]["full_name"] == REPO,
        "不是本仓完成事件",
    )
    current = release.api(f"{API}/actions/runs/{run['id']}")
    media.check_run(current, workflow["id"])
    require(
        all(
            current[k] == run[k]
            for k in ("id", "run_number", "run_attempt", "head_sha", "event")
        ),
        "上游已重跑或事件不符",
    )
    return run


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


def publish(tag, linux, folder, expected):
    commit = linux["commit"]
    releases = list_releases()
    matches = [r for r in releases if r["tag_name"] == tag]
    require(len(matches) <= 1, "存在重名的 Nightly 版本")
    existing = matches[0] if matches else None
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
    with tempfile.TemporaryDirectory() as temp:
        subprocess.run(
            ["gh", "release", "download", tag, "--repo", REPO, "--dir", temp],
            check=True,
        )
        require(
            {f.name: sha(f) for f in Path(temp).iterdir()} == expected,
            "公开下载校验失败",
        )
    return result


def collect(run, root):
    """交接件清理后重试时，只从已公开的同批附件回读，仍以两份原回执核验。"""
    tag, linux, digests = media.verify_receipts(run, root)
    published = [
        item
        for item in list_releases()
        if item["tag_name"] == tag and not item["draft"]
    ]
    if published:
        check_tag(tag, linux["commit"], published=True)
        dest = root / "published"
        dest.mkdir()
        subprocess.run(
            ["gh", "release", "download", tag, "--repo", REPO, "--dir", dest],
            check=True,
        )
        for name in digests:
            require(
                (dest / name).is_file() and not (dest / name).is_symlink(),
                "缺少公开原件",
            )
            platform = root / ("windows" if name == media.WINDOWS else "linux")
            platform.mkdir(exist_ok=True)
            shutil.move(dest / name, platform / name)
    else:
        for platform in ("linux", "windows"):
            download(run, "media-" + platform, root / platform)


def main():
    require(
        os.environ["GITHUB_EVENT_NAME"] == "workflow_run"
        and os.environ["GITHUB_REPOSITORY"] == REPO
        and os.environ["GITHUB_REF"] == "refs/heads/main"
        and os.environ["NIGHTLY_PUBLISH_ENABLED"] == "true",
        "未授权的发布入口",
    )
    run = upstream(read(Path(os.environ["GITHUB_EVENT_PATH"])))
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        receipt(run, "linux", "nightly.json", root)
        batch = read(root / "nightly.json")
        media.check_receipt(run, batch)
        if batch["publish_mode"] == "off":
            print("原批次未请求公开分发")
            return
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
