#!/usr/bin/python3
"""安装在部署检出目录以外，作为 Actions 公钥的服务端强制命令。"""
import os
import re
import subprocess
import sys
import tempfile

ORIGIN = "https://github.com/jieluelue-droid/zdmj.git"
BRANCH = "feature/job-assistant-demo"


def accepted_revision(command):
    """仅接受固定发布动词和一个完整的小写 Git 提交号。"""
    match = re.fullmatch(r"zdmj-release ([a-f0-9]{40})", command)
    return match.group(1) if match else None


def release_script(revision, environment, origin=ORIGIN, branch=BRANCH):
    """从固定仓库与分支读取当前提交中的发布脚本，支持首次上线及脚本升级。"""
    configured = subprocess.check_output(["git", "remote", "get-url", "origin"], env=environment, text=True).strip()
    if configured != origin:
        raise RuntimeError("部署检出的 Git 来源不匹配")
    ref = "refs/remotes/origin/" + branch
    subprocess.run(["git", "fetch", "--quiet", "origin", "refs/heads/" + branch + ":" + ref],
                   env=environment, check=True, timeout=120)
    tip = subprocess.check_output(["git", "rev-parse", ref], env=environment, text=True).strip()
    if tip != revision:
        return None
    return subprocess.check_output(["git", "show", revision + ":deploy/release.sh"], env=environment)


def main():
    """使用服务端固定的路径、分支及环境交给本项目发布脚本。"""
    revision = accepted_revision(os.environ.get("SSH_ORIGINAL_COMMAND", ""))
    if not revision:
        print("此发布身份仅接受本项目完整提交号", file=sys.stderr)
        return 64
    os.chdir("/srv/zdmj-demo")
    environment = {
        "HOME": "/root", "LANG": "C.UTF-8", "PATH": "/usr/local/bin:/usr/bin:/bin",
        "RELEASE_BRANCH": BRANCH, "RELEASE_ENV_FILE": "/etc/zdmj/production.env", "GIT_TERMINAL_PROMPT": "0",
    }
    script = release_script(revision, environment)
    if script is None:
        print("release_skipped")
        return 0
    with tempfile.NamedTemporaryFile(prefix="zdmj-release-", suffix=".sh") as temp:
        temp.write(script)
        temp.flush()
        return subprocess.run(["/bin/bash", temp.name, revision], env=environment,
                              stdin=subprocess.DEVNULL).returncode


if __name__ == "__main__":
    sys.exit(main())
