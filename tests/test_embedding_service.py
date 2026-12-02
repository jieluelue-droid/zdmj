"""独立验证内部 BGE 服务的 HTTP 契约与小批推理。"""

import base64
import http.client
import importlib.util
import io
import json
import math
import os
import struct
import threading
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from deploy.embeddings import server


class EmbeddingStartupTests(unittest.TestCase):
    def test_telemetry_is_disabled_before_opening_single_thread_cpu_session(self):
        """在载入模型文件之前验证已关闭遥测并选定串行 CPU 推理。"""
        runtime = Mock()

        def open_session(path, sess_options, providers):
            """在模拟的运行时入口检查生效顺序，并模拟模型文件缺失。"""
            runtime.disable_telemetry_events.assert_called_once_with()
            self.assertEqual(providers, ["CPUExecutionProvider"])
            self.assertEqual(sess_options.execution_mode, runtime.ExecutionMode.ORT_SEQUENTIAL)
            self.assertEqual((sess_options.intra_op_num_threads, sess_options.inter_op_num_threads), (1, 1))
            raise FileNotFoundError(path)

        runtime.InferenceSession.side_effect = open_session
        with patch.dict("sys.modules", {"onnxruntime": runtime, "tokenizers": Mock()}), patch.dict(os.environ):
            with self.assertRaises(FileNotFoundError):
                server.BgeModel.load(Path("missing"))


class EmbeddingHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """在临时本机端口启动真实 HTTP 服务，使用可预测的测试向量。"""
        def embed(texts):
            """用原文顺序生成向量，并模拟包含敏感内容的模型异常。"""
            if texts == ["私人简历正文"]:
                raise RuntimeError(texts[0])
            return [[float(len(text))] + [0.0] * 511 for text in texts], len(texts) * 3

        cls.service = server.EmbeddingServer(("127.0.0.1", 0), embed)
        cls.worker = threading.Thread(target=cls.service.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        """结束 HTTP 线程并释放本机监听端口。"""
        cls.service.shutdown()
        cls.worker.join()
        cls.service.server_close()

    def request(self, method, path, body=None, headers=None):
        """通过真实套接字读取服务的状态码和 JSON 响应。"""
        conn = http.client.HTTPConnection(*self.service.server_address, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def post(self, **fields):
        """向嵌入端点发送指定字段的 JSON 请求。"""
        payload = {"model": "bge-small-zh-v1.5", **fields}
        return self.request("POST", "/v1/embeddings", json.dumps(payload).encode())

    def test_ready_and_ordered_embeddings(self):
        """健康端点返回就绪，批量响应按输入顺序提供向量、序号与词元数。"""
        status, result = self.request("GET", "/healthz")
        self.assertEqual((status, result["status"]), (200, "ok"))
        status, result = self.post(input=["后端", "数据分析师"])
        self.assertEqual((status, result["object"], result["model"]), (200, "list", "bge-small-zh-v1.5"))
        self.assertEqual([(row["index"], row["object"], len(row["embedding"]), row["embedding"][0])
                          for row in result["data"]], [(0, "embedding", 512, 2), (1, "embedding", 512, 5)])
        self.assertEqual(result["usage"], {"prompt_tokens": 6, "total_tokens": 6})

    def test_single_string_and_sdk_base64_format(self):
        """单字符串可用 SDK 默认的 base64 格式读取为小端 float32。"""
        status, result = self.post(input="中文", encoding_format="base64")
        self.assertEqual(status, 200)
        vector = struct.unpack("<512f", base64.b64decode(result["data"][0]["embedding"], validate=True))
        self.assertEqual(vector[0], 2.0)

    def test_invalid_requests_and_private_model_error(self):
        """拒绝非法输入与过大请求，并隐藏模型异常中的简历原文。"""
        for fields in ({"input": []}, {"input": ["岗位", 1]}, {"input": [" "]}, {"input": ["岗位"] * 33},
                       {"input": "岗位", "model": "other"}, {"input": "岗位", "dimensions": 10}):
            with self.subTest(fields=list(fields)):
                self.assertEqual(self.post(**fields)[0], 400)
        self.assertEqual(self.request("POST", "/v1/embeddings", b"{")[0], 400)
        self.assertEqual(self.request("POST", "/v1/embeddings", b"", {"Content-Length": "9999999"})[0], 413)
        with redirect_stderr(io.StringIO()) as logs:
            status, result = self.post(input="私人简历正文")
        self.assertEqual(status, 500)
        self.assertNotIn("私人简历正文", json.dumps(result, ensure_ascii=False))
        self.assertNotIn("私人简历正文", logs.getvalue())


@unittest.skipUnless(importlib.util.find_spec("numpy") and importlib.util.find_spec("tokenizers"),
                     "推理测试需在含 numpy、tokenizers 的服务环境执行")
class EmbeddingModelTests(unittest.TestCase):
    def make_model(self, token_types=True):
        """用真实分词器和可预测的 ONNX 输出区分 CLS 与填充位置。"""
        import numpy as np
        from tokenizers import Tokenizer, models, normalizers, pre_tokenizers, processors

        vocab = {"[PAD]": 0, "[CLS]": 1, "[SEP]": 2, "后": 3, "前": 4, "[UNK]": 5}
        tokenizer = Tokenizer(models.WordPiece(vocab, unk_token="[UNK]"))
        tokenizer.normalizer = normalizers.BertNormalizer()
        tokenizer.pre_tokenizer = pre_tokenizers.BertPreTokenizer()
        tokenizer.post_processor = processors.TemplateProcessing(
            single="[CLS] $A [SEP]", special_tokens=[("[CLS]", 1), ("[SEP]", 2)])
        inputs = [SimpleNamespace(name="input_ids", type="tensor(int64)"),
                  SimpleNamespace(name="attention_mask", type="tensor(int64)")]
        if token_types:
            inputs.append(SimpleNamespace(name="token_type_ids", type="tensor(int32)"))
        outputs = [SimpleNamespace(name="pooler_output", shape=[None, 512]),
                   SimpleNamespace(name="last_hidden_state", shape=[None, None, 512])]
        batch_sizes = []

        def run(names, feed):
            """只接收导出图声明的输入，并用首个词元生成可核查的 CLS。"""
            self.assertEqual(names, ["last_hidden_state"])
            self.assertEqual(set(feed), {entry.name for entry in inputs})
            if token_types:
                self.assertEqual(feed["token_type_ids"].dtype, np.int32)
            ids = feed["input_ids"]
            batch_sizes.append(len(ids))
            hidden = np.ones((*ids.shape, 512), dtype=np.float32)
            hidden[:, 0, :] = 0
            hidden[:, 0, 0] = ids[:, 1]
            hidden[:, 0, 1] = 4
            return [hidden]

        graph = SimpleNamespace(get_inputs=inputs.copy, get_outputs=outputs.copy, run=run)
        return server.BgeModel(tokenizer, graph), batch_sizes

    def test_long_batch_preserves_order_truncation_and_cls(self):
        """32 条输入分为小批，长文本截断至 512，短文本填充不计入词元数。"""
        for token_types in (False, True):
            with self.subTest(token_types=token_types):
                model, sizes = self.make_model(token_types)
                vectors, tokens = model.embed(["后", "前" * 700] * 16)
                self.assertLessEqual(max(sizes), 4)
                self.assertEqual(len(vectors), 32)
                self.assertEqual(tokens, (3 + 512) * 16)
                for index, vector in enumerate(vectors):
                    self.assertEqual(len(vector), 512)
                    self.assertAlmostEqual(vector[0], 0.6 if index % 2 == 0 else math.sqrt(0.5))
                    self.assertAlmostEqual(math.sqrt(sum(x * x for x in vector)), 1.0)

    def test_bad_dimensions_zero_and_nonfinite_cls(self):
        """维度错误、全零或非有限 CLS 都不能进入索引。"""
        import numpy as np

        for width, component in ((511, 1), (512, 0), (512, float("nan")), (512, float("inf"))):
            with self.subTest(width=width, component=component):
                hidden = np.full((1, 2, width), component, dtype=np.float32)
                with self.assertRaises(ValueError):
                    server.normalize_cls(hidden, 1)

    def test_finite_nonzero_cls_can_be_normalized_at_small_scale(self):
        """有限非零的 float32 向量在计算模长时仍应保留方向。"""
        import numpy as np

        hidden = np.zeros((1, 1, 512), dtype=np.float32)
        hidden[0, 0, :2] = [3e-30, 4e-30]
        vector, = server.normalize_cls(hidden, 1)
        self.assertAlmostEqual(vector[0], 0.6)
        self.assertAlmostEqual(vector[1], 0.8)
