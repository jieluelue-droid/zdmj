# 推荐质量评测

共 6 份模拟简历。浏览器已运行 6 份。配对标签 60 组，人工复核 0 组。

| 简历 | 运行结果 | 首批命中／人工标注合适总数 | 首张卡片 | 已核资格误荐 | 展示后待核 |
| --- | --- | --- | --- | --- | --- |
| resume-01 | recommendations | 不适用 | 50144.6 ms | — | 3 |
| resume-02 | recommendations | 不适用 | 42743.2 ms | — | 3 |
| resume-03 | recommendations | 不适用 | 58545.5 ms | — | 2 |
| resume-04 | recommendations | 不适用 | 35360.9 ms | — | 2 |
| resume-05 | clarification | 不适用 | — | — | 0 |
| resume-06 | no_match | 不适用 | — | — | 0 |

已核查 0 张，已核误荐 0 张，待核实 10 张。
有人工标签且无正样本 0 份，展示已标正样本 0 份。
检索完成零结果 1 份，模型或服务失败 0 份，浏览器异常 0 份，未运行 0 份。

质量验收未完成。

## 待复核及失败记录

- resume-01 · 岗位 48 · 待人工核实 · 请求 7ae7b56e-19ae-4ac5-aa7a-24efa327beae
- resume-01 · 岗位 56 · 待人工核实 · 请求 7ae7b56e-19ae-4ac5-aa7a-24efa327beae
- resume-01 · 岗位 58 · 待人工核实 · 请求 7ae7b56e-19ae-4ac5-aa7a-24efa327beae
- resume-02 · 岗位 48 · 待人工核实 · 请求 6f4b50dd-7cec-4ff4-8601-0d2c031b6277
- resume-02 · 岗位 56 · 待人工核实 · 请求 6f4b50dd-7cec-4ff4-8601-0d2c031b6277
- resume-02 · 岗位 58 · 待人工核实 · 请求 6f4b50dd-7cec-4ff4-8601-0d2c031b6277
- resume-03 · 岗位 56 · 待人工核实 · 请求 1a76f4dc-df54-41aa-99f8-09940b90f970
- resume-03 · 岗位 58 · 待人工核实 · 请求 1a76f4dc-df54-41aa-99f8-09940b90f970
- resume-04 · 岗位 48 · 待人工核实 · 请求 ed3ced9f-c9f4-49c6-ac93-9e5ca986f9e4
- resume-04 · 岗位 56 · 待人工核实 · 请求 ed3ced9f-c9f4-49c6-ac93-9e5ca986f9e4

启动接有真实模型的应用后，执行 `uv run python -m scripts.evaluate run`。浏览器观测包括实际展示卡、原始证据、首批岗位、模型配置和首次展示耗时。

以当次请求编号记录每张卡的资格、职责引文和人工核对信息，标明 `human_reviewed`、复核人和时间。执行 `uv run python -m scripts.evaluate report` 更新此页。 [浏览器观测](../eval/runs.jsonl) · [卡片复核](../eval/reviewed-cards.jsonl)
