# 央国企求职助手 Demo 交付说明

截至北京时间 2026-12-02 02:13:49，项目已完成本地开发和浏览器实测。公网访问检查按用户要求暂停，线上版本和持续可用性待核验。源码和已提交修改可随 Git 历史复查。[项目仓库](https://github.com/jieluelue-droid/zdmj/tree/feature/job-assistant-demo) · [公网可用性登记](availability.md)

## 本地运行与复查

部署入口使用 HTTP，默认端口为 TCP 7081。从公网访问时，在 ECS 安全组的入方向放行该端口。[注册页](http://101.200.80.8:7081/register)

使用 Python 3.12.16、PostgreSQL 17 和 pgvector。生产推荐通过 Docker 内网地址 `http://embeddings:8080/v1` 调用 `bge-small-zh-v1.5`，以 512 维向量检索岗位。ONNX Runtime CPU 使用一个进程和一个推理线程，容器配额为 0.75 vCPU。发布脚本在服务就绪后为新增或变更的岗位生成索引。[生产配置](../compose.prod.yaml)

本地开发时，留空 `EMBED_MODEL` 可使用 PostgreSQL 文本检索。交付评测中的六份简历使用了该配置。[环境变量样板](../.env.example) · [评测报告](evaluation.md)

```sh
uv sync --frozen
docker compose up -d db
uv run python -m app.migrate
uv run python -m app.jobs.store import delivery/jobs.json
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

在浏览器打开本机注册页后，可从聊天页输入背景或上传文字版 PDF。推荐卡可查看公告、报名依据和职责原句。历史会话保留卡片顺序，可以继续追问。[本机注册页](http://127.0.0.1:8000/register)

## 实际结果与验收范围

- 本机完整测试套件通过 97 项，含 Chromium 端到端测试。测试依赖报告 1 个弃用提示，运行结果为全部通过。[浏览器用例](../tests/e2e/test_student_journey.py)
- 两批共 218 个站内岗位 ID。9 组共 20 条卡片的公开原文、单位、地点、日期和学历完全相同，每组只展示一条，得到 207 个展示条目。17 岗有雇主原页，16 岗有采集时的报名开放依据，202 岗待核实。所有原始 ID 与来源均可追溯。[去重合并清单](岗位去重合并.json) · [原始岗位及证据](jobs.json) · [采集覆盖](coverage.md)
- 六份模拟简历走本机浏览器和真实对话模型。四份分别展示 4、4、2、3 张卡片，一份收到补充信息的澄清提示，一份得到零匹配。四份有卡片的首张展示耗时约 27.82–60.26 秒。13 张卡片中有 36 对直接或部分支持的双引文，已用程序逐字核对各自的公告摘录和模拟简历。[浏览器观测](../eval/runs.jsonl) · [评测报告](evaluation.md)
- 在首批 118 岗的本机演示中，上传并确认文字版 PDF 后，从提交推荐请求到浏览器显示首张卡片用时 32.71 秒。按推荐顺序追问第二个岗位，定位到本地数据库岗位 ID 56，即中金项目实习生-股本业务 J17857。[本机登记](availability.md)
- 60 组简历与岗位标注由智能体拟稿，正式人工复核为 0/60。真实展示的 13 张卡片，人工复核为 0/13。人工标注命中率、资格误荐率和整体推荐质量的验收结果待人工复核。[标注草案](../eval/labels.jsonl) · [卡片复核文件](../eval/reviewed-cards.jsonl)

## 发布状态与耗时

首批 118 岗的 Docker 自动发布已成功，工作流记录了实际构建的提交，公网检查已跳过。[发布记录](https://github.com/jieluelue-droid/zdmj/actions/runs/46708837895)

GitHub Actions 首个相关运行 46705108485 的 CI test 已通过，公网检查未通过，后续公网访问检查已暂停。工作流的 `VERIFY_PUBLIC_ACCESS` 默认为关闭，只有显式设为 `true` 才运行公开入口检查。后续发布使用对应运行页面提供的提交号和发布日志核对版本。[该次运行](https://github.com/jieluelue-droid/zdmj/actions/runs/46705108485) · [后续运行记录](https://github.com/jieluelue-droid/zdmj/actions) · [发布工作流](../.github/workflows/deploy.yml)

实际开工于 2026-12-02 00:43:42（北京时间）。截至本页记录时间，起止经过 1 小时 30 分 7 秒。考题实际送达时间尚未取得，24 小时期限待据原始收题记录核对。可见协作对话有私下交付版本。[协作记录索引](collaboration/README.md)
