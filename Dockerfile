FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai

WORKDIR /app

RUN sed -i 's|deb.debian.org|mirrors.aliyun.com|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; \
    apt-get update && apt-get install -y --no-install-recommends \
        curl git openssh-client ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# torch 固定 CPU 版，避免拉取数 GB 的 CUDA 依赖
# 按 CPU 架构分流：Apple Silicon(macOS 评测机)构建出的是 aarch64 镜像，
# 官方 +cpu 轮子只有 x86_64，故 aarch64 走 PyPI 的 manylinux aarch64 轮子（CPU 版，无 CUDA）
RUN pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple && \
    if [ "$(uname -m)" = "aarch64" ]; then \
        pip install -i https://pypi.tuna.tsinghua.edu.cn/simple "torch==2.4.1" \
        || echo "torch 未安装：Arm 平台降级为词典 + 规则"; \
    else \
        pip install -i https://pypi.tuna.tsinghua.edu.cn/simple \
            "https://download.pytorch.org/whl/cpu/torch-2.4.1%2Bcpu-cp311-cp311-linux_x86_64.whl" \
        || pip install -i https://pypi.tuna.tsinghua.edu.cn/simple \
            "https://mirrors.aliyun.com/pytorch-wheels/cpu/torch-2.4.1%2Bcpu-cp311-cp311-linux_x86_64.whl" \
        || pip install -i https://pypi.tuna.tsinghua.edu.cn/simple "torch==2.4.1" \
        || echo "torch 未安装：降级为词典 + 规则"; \
    fi

COPY requirements.txt /app/requirements.txt
RUN pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r /app/requirements.txt

COPY . /app

EXPOSE 8000
CMD ["uvicorn", "GUI:app", "--app-dir", "src", "--host", "0.0.0.0", "--port", "8000"]
