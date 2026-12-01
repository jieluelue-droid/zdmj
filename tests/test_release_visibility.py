from pathlib import Path


def test_public_smoke_requires_explicit_workflow_setting():
    """发布只核对容器版本与就绪状态，公网访问测试需显式开启。"""
    deploy = Path("deploy/release.sh").read_text(encoding="utf-8")
    workflow = Path(".github/workflows/deploy.yml").read_text(encoding="utf-8")
    assert "scripts.smoke" not in deploy
    assert "release_ready=" in deploy and ".State.Health.Status" in deploy
    step = workflow.split("Verify public service from the runner", 1)[1]
    assert "vars.VERIFY_PUBLIC_ACCESS == 'true'" in step.split("run:", 1)[0]
