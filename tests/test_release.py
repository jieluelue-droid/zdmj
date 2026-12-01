import pytest


def test_forced_ssh_entry_only_accepts_one_release_revision():
    """发布身份只能提交固定命令与一项完整 SHA。"""
    from deploy.ssh_entrypoint import accepted_revision
    sha = "a" * 40
    assert accepted_revision("zdmj-release " + sha) == sha
    for command in ("", "pwd", "zdmj-release short", "zdmj-release " + sha + " other", "zdmj-release " + sha + "\n"):
        assert accepted_revision(command) is None


def test_revision_is_visible(api, monkeypatch):
    """确认数据库和向量扩展就绪时，公网端点返回部署版本。"""
    monkeypatch.setenv("APP_REVISION", "test-revision")
    response = api.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "revision": "test-revision"}


def test_smoke_refuses_wrong_revision(api, monkeypatch):
    """从外部核对版本，路由正常但版本不符也会失败。"""
    from scripts.smoke import check
    monkeypatch.setenv("APP_REVISION", "current")
    with pytest.raises(RuntimeError, match="版本"):
        check(api, "http://testserver", "previous")
    check(api, "http://testserver", "current")


def test_stale_release_skips_before_checkout_and_docker(tmp_path, monkeypatch):
    """在独立临时仓库验证旧 SHA 不会切走当前代码或运行 Docker。"""
    import os
    from pathlib import Path
    import shutil
    import subprocess

    bash = str(Path(shutil.which("git")).resolve().parents[1] / "bin" / "bash.exe") if os.name == "nt" else "bash"
    source, clone = tmp_path / "source", tmp_path / "deploy"
    subprocess.run(["git", "init", "-q", "-b", "feature/student-release", str(source)], check=True)
    script = source / "release.sh"
    shutil.copyfile(Path(__file__).resolve().parents[1] / "deploy" / "release.sh", script)
    subprocess.run(["git", "add", "release.sh"], cwd=source, check=True)
    git_commit = ["git", "-c", "user.name=Release Test", "-c", "user.email=test@localhost",
                  "-c", "commit.gpgsign=false", "commit", "-qm"]
    subprocess.run([*git_commit, "first"], cwd=source, check=True)
    old = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
    subprocess.run([*git_commit, "second", "--allow-empty"], cwd=source, check=True)
    subprocess.run(["git", "clone", "-q", str(source), str(clone)], check=True)
    tip = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=clone, text=True).strip()
    command = ["bash", "release.sh", old]
    if os.name == "nt":
        # 单进程版本检查不涉及并发，Git Bash 自带的 Windows 环境没有 flock。
        command = [bash, "-c", "flock() { :; }; export -f flock; bash release.sh \"$1\"", "_", old]
    result = subprocess.run(command, cwd=clone, check=True, capture_output=True, text=True,
                            env={**os.environ, "RELEASE_BRANCH": "feature/student-release"})
    assert "release_skipped" in result.stdout.splitlines()
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=clone, text=True).strip() == tip

    # 旧检出没有 deploy/release.sh，首次发布必须从新提交直接取得该脚本。
    from deploy.ssh_entrypoint import release_script
    source_script = source / "deploy" / "release.sh"
    source_script.parent.mkdir()
    source_script.write_bytes(b"echo updated\n")
    subprocess.run(["git", "add", "deploy/release.sh"], cwd=source, check=True)
    subprocess.run([*git_commit, "new release script"], cwd=source, check=True)
    newest = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
    monkeypatch.chdir(clone)
    origin = subprocess.check_output(["git", "remote", "get-url", "origin"], text=True).strip()
    assert not (clone / "deploy" / "release.sh").exists()
    assert release_script(old, os.environ, origin, "feature/student-release") is None
    assert release_script(newest, os.environ, origin, "feature/student-release") == b"echo updated\n"
