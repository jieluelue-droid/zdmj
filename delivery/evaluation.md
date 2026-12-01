# 推荐质量评测

共 6 份模拟简历。浏览器已运行 6 份。配对标签 60 组，人工复核 0 组。

| 简历 | 运行结果 | 首批命中／人工标注合适总数 | 首张卡片 | 已核资格误荐 | 展示后待核 |
| --- | --- | --- | --- | --- | --- |
| resume-01 | recommendations | 不适用 | 27823.7 ms | — | 4 |
| resume-02 | recommendations | 不适用 | 60255.2 ms | — | 4 |
| resume-03 | recommendations | 不适用 | 42657.6 ms | — | 2 |
| resume-04 | recommendations | 不适用 | 39716.4 ms | — | 3 |
| resume-05 | clarification | 不适用 | — | — | 0 |
| resume-06 | no_match | 不适用 | — | — | 0 |

已核查 0 张，已核误荐 0 张，待核实 13 张。
有人工标签且无正样本 0 份，展示已标正样本 0 份。
检索完成零结果 1 份，模型或服务失败 0 份，浏览器异常 0 份，未运行 0 份。

质量验收未完成。

## 待复核及失败记录

- resume-01 · 岗位 48 · 待人工核实 · 请求 abd8106e-00e1-429b-828a-20d8ebe37d46
- resume-01 · 岗位 56 · 待人工核实 · 请求 abd8106e-00e1-429b-828a-20d8ebe37d46
- resume-01 · 岗位 58 · 待人工核实 · 请求 abd8106e-00e1-429b-828a-20d8ebe37d46
- resume-01 · 岗位 207 · 待人工核实 · 请求 abd8106e-00e1-429b-828a-20d8ebe37d46
- resume-02 · 岗位 48 · 待人工核实 · 请求 e7d7b970-26d2-49a2-af2b-8f4b88c70859
- resume-02 · 岗位 56 · 待人工核实 · 请求 e7d7b970-26d2-49a2-af2b-8f4b88c70859
- resume-02 · 岗位 58 · 待人工核实 · 请求 e7d7b970-26d2-49a2-af2b-8f4b88c70859
- resume-02 · 岗位 207 · 待人工核实 · 请求 e7d7b970-26d2-49a2-af2b-8f4b88c70859
- resume-03 · 岗位 56 · 待人工核实 · 请求 46803b58-83ee-48bd-8826-42a2e218d955
- resume-03 · 岗位 58 · 待人工核实 · 请求 46803b58-83ee-48bd-8826-42a2e218d955
- resume-04 · 岗位 48 · 待人工核实 · 请求 270a8f7c-21cf-4415-8a7a-e84a3da320a3
- resume-04 · 岗位 56 · 待人工核实 · 请求 270a8f7c-21cf-4415-8a7a-e84a3da320a3
- resume-04 · 岗位 207 · 待人工核实 · 请求 270a8f7c-21cf-4415-8a7a-e84a3da320a3

启动接有真实模型的应用后，执行 `uv run python -m scripts.evaluate run`。浏览器观测包括实际展示卡、原始证据、首批岗位、模型配置和首次展示耗时。

以当次请求编号记录每张卡的资格、职责引文和人工核对信息，标明 `human_reviewed`、复核人和时间。执行 `uv run python -m scripts.evaluate report` 更新此页。 [浏览器观测](../eval/runs.jsonl) · [卡片复核](../eval/reviewed-cards.jsonl)
