FROM python:3.11-slim

# backup 容器需要 git 与 openssh-client 才能推送；api 健康检查需要 curl
RUN apt-get update && apt-get install -y --no-install-recommends \
        git openssh-client curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
# 内网直连 pypi 过慢，固定国内镜像源保证构建可重复
RUN pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt

COPY . .

EXPOSE 8000
