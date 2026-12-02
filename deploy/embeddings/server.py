"""用单进程 ONNX Runtime CPU 提供内网 BGE 向量接口。"""

import base64
import json
import os
import struct
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

MODEL = "bge-small-zh-v1.5"
DIMENSIONS = 512
MAX_TOKENS = 512
MAX_INPUTS = 32
MICROBATCH_SIZE = 2
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_TEXT_CHARS = 64 * 1024


def normalize_cls(hidden, batch_size):
    """取各条文本的首个词元，校验 512 维 CLS 并做 L2 归一化。"""
    import numpy as np

    if hidden.ndim != 3 or hidden.shape[0] != batch_size or hidden.shape[1] < 1 or hidden.shape[2] != DIMENSIONS:
        raise ValueError("模型的词元向量维度有误")
    # 以 float64 计算模长，使有限的 float32 分量平方时仍可表示。
    cls = hidden[:, 0, :].astype(np.float64, copy=False)
    norms = np.linalg.norm(cls, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or (norms <= 0).any():
        raise ValueError("模型返回无效 CLS 向量")
    return (cls / norms).tolist()


class BgeModel:
    def __init__(self, tokenizer, session):
        """配置按批补齐的 BERT 分词器，并读取导出图声明的输入与输出。"""
        self.tokenizer = tokenizer
        self.session = session
        self.tokenizer.enable_truncation(max_length=MAX_TOKENS, direction="right")
        self.tokenizer.enable_padding(direction="right", pad_id=tokenizer.token_to_id("[PAD]"), pad_token="[PAD]")
        attributes = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}
        dtypes = {"tensor(int64)": "int64", "tensor(int32)": "int32"}
        self.inputs = [(item.name, attributes[item.name], dtypes[item.type]) for item in session.get_inputs()]
        outputs = [out.name for out in session.get_outputs() if len(out.shape) == 3]
        if "last_hidden_state" in outputs:
            self.output = "last_hidden_state"
        elif len(outputs) == 1:
            self.output = outputs[0]
        else:
            raise ValueError("无法确定模型的词元向量输出")

    @classmethod
    def load(cls, folder):
        """载入本地模型，用单线程 CPU 会话试算成功后才接受请求。"""
        os.environ["TOKENIZERS_PARALLELISM"] = "false"
        import onnxruntime as ort
        from tokenizers import Tokenizer

        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        options.enable_cpu_mem_arena = False
        session = ort.InferenceSession(str(folder / "model.onnx"), sess_options=options,
                                       providers=["CPUExecutionProvider"])
        model = cls(Tokenizer.from_file(str(folder / "tokenizer.json")), session)
        model.embed(["就绪"])
        return model

    def embed(self, texts):
        """保持原文和顺序逐小批推理，累计实际参与运算的非填充词元数。"""
        import numpy as np

        vectors = []
        tokens = 0
        for start in range(0, len(texts), MICROBATCH_SIZE):
            encoded = self.tokenizer.encode_batch(texts[start:start + MICROBATCH_SIZE])
            feed = {name: np.asarray([getattr(item, attribute) for item in encoded], dtype=dtype)
                    for name, attribute, dtype in self.inputs}
            hidden, = self.session.run([self.output], feed)
            vectors.extend(normalize_cls(hidden, len(encoded)))
            tokens += sum(sum(item.attention_mask) for item in encoded)
        return vectors, tokens


def parse_request(body):
    """校验请求中的模型、向量格式、文本类型和数量，并保留输入原文。"""
    data = json.loads(body.decode("utf-8"))
    if not isinstance(data, dict) or data.get("model") != MODEL or data.get("dimensions", DIMENSIONS) != DIMENSIONS:
        raise ValueError("请求模型或维度有误")
    encoding = data.get("encoding_format", "float")
    if encoding not in ("float", "base64"):
        raise ValueError("不支持该向量格式")
    texts = data.get("input")
    if isinstance(texts, str):
        texts = [texts]
    if not isinstance(texts, list) or not 1 <= len(texts) <= MAX_INPUTS:
        raise ValueError("输入条数有误")
    for item in texts:
        if not isinstance(item, str) or len(item) > MAX_TEXT_CHARS or not item.strip():
            raise ValueError("输入文本有误")
        item.encode("utf-8")  # 拒绝 JSON 转义形成的孤立代理字符。
    return texts, encoding


class EmbeddingServer(HTTPServer):
    def __init__(self, address, embed):
        """绑定单线程 HTTP 监听器和共享模型的推理方法。"""
        self.embed = embed
        super().__init__(address, EmbeddingHandler)


class EmbeddingHandler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, format, *args):
        """省略含原始请求行的默认日志，避免在路径中记录个人资料。"""

    def reply(self, status, payload):
        """以 UTF-8 JSON 响应，并标明准确的字节长度。"""
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        """用固定错误说明响应，屏蔽请求原文与底层推理异常。"""
        error_type = "server_error" if code >= 500 else "invalid_request_error"
        self.reply(code, {"error": {"type": error_type, "message": self.responses.get(code, ("HTTP error",))[0]}})

    def do_GET(self):
        """在模型完成载入及试算后报告就绪状态。"""
        if self.path == "/healthz":
            self.reply(200, {"status": "ok", "model": MODEL, "dimensions": DIMENSIONS})
        else:
            self.send_error(404)

    def do_POST(self):
        """检查请求大小，生成 OpenAI 兼容的有序嵌入响应。"""
        if self.path != "/v1/embeddings":
            return self.send_error(404)
        if "Content-Length" not in self.headers:
            return self.send_error(411)
        try:
            size = int(self.headers["Content-Length"])
            if "Transfer-Encoding" in self.headers or size <= 0:
                return self.send_error(400)
            if size > MAX_BODY_BYTES:
                return self.send_error(413)
            body = self.rfile.read(size)
            if len(body) != size:
                return self.send_error(400)
            texts, encoding = parse_request(body)
        except (ValueError, RecursionError):
            return self.send_error(400)
        except TimeoutError:
            return self.send_error(408)
        try:
            vectors, tokens = self.server.embed(texts)
            if encoding == "base64":
                vectors = [base64.b64encode(struct.pack(f"<{DIMENSIONS}f", *v)).decode("ascii") for v in vectors]
        except Exception as error:
            print(f"BGE inference failed ({type(error).__name__})", file=sys.stderr, flush=True)
            return self.send_error(500)
        rows = [{"object": "embedding", "index": index, "embedding": vector} for index, vector in enumerate(vectors)]
        self.reply(200, {"object": "list", "model": MODEL, "data": rows,
                         "usage": {"prompt_tokens": tokens, "total_tokens": tokens}})


def main():
    """从模型目录启动内部 8080 服务。"""
    folder = Path(os.environ.get("BGE_MODEL_DIR", f"/models/{MODEL}"))
    model = BgeModel.load(folder)
    with EmbeddingServer(("0.0.0.0", 8080), model.embed) as service:
        service.serve_forever()


if __name__ == "__main__":
    main()
