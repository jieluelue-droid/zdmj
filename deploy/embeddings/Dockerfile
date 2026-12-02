FROM python:3.12.16-slim-bookworm

ARG MODEL_HUB=https://huggingface.co
# Xenova 将 BAAI 原模型导出为 FP32 ONNX；此版本分词器与 BAAI 发布文件相同。
ARG MODEL_REVISION=75c43b069aac4d136ba6bc1122f995fedcfd2781
WORKDIR /models/bge-small-zh-v1.5
RUN /usr/lib/apt/apt-helper -o Acquire::Retries=2 -o Acquire::https::Timeout=30 download-file \
        "$MODEL_HUB/Xenova/bge-small-zh-v1.5/resolve/$MODEL_REVISION/onnx/model.onnx" model.onnx \
        SHA256:69a0b846f4f116b5e6aabf9546ea6754d02264f3211a13a1bd69b31b8040749a \
    && /usr/lib/apt/apt-helper -o Acquire::Retries=2 -o Acquire::https::Timeout=30 download-file \
        "$MODEL_HUB/Xenova/bge-small-zh-v1.5/resolve/$MODEL_REVISION/tokenizer.json" tokenizer.json \
        SHA256:48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26 \
    && chmod 0444 model.onnx tokenizer.json

WORKDIR /app
ARG PIP_INDEX_URL=https://pypi.org/simple
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --only-binary=:all: --no-deps --index-url "$PIP_INDEX_URL" -r requirements.txt \
    && python -m pip check
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TOKENIZERS_PARALLELISM=false \
    OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
COPY server.py .
USER 65534:65534
EXPOSE 8080
CMD ["python", "server.py"]
