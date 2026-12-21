# CoEvoDB 阶段 0 实验环境。基础镜像与 SQLSolver 的测试环境一致：Ubuntu 22.04。
FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive \
    TZ=Etc/UTC \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8

# 构建 SQLite：build-essential、tcl（tclsh 生成 amalgamation）、git、ccache。
# sqlite3：系统自带 CLI，只用于测试 run_sql.py / canon.py，不用于实验。
# openjdk-17：SQLSolver 需要（Gradle 与 QED 的工具链留到 T8 再装，见 logs/decisions.md）。
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential tcl tcl-dev git ccache ca-certificates curl unzip xz-utils \
        sqlite3 \
        python3.11 python3.11-venv python3.11-dev \
        openjdk-17-jdk-headless \
    && rm -rf /var/lib/apt/lists/*

# 上面 apt 装的 python3.11 实际是 3.11.0rc1，只为复用该层缓存而保留，不使用。
# 实验用的 Python 由 uv 安装正式版 3.11（python-build-standalone），虚拟环境在 /opt/venv。
ARG UV_VERSION=0.13.13
ARG PYTHON_VERSION=3.11
RUN curl -LsSf --retry 5 \
        "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz" \
        | tar -xz -C /usr/local/bin --strip-components=1 \
    && UV_PYTHON_INSTALL_DIR=/opt/python uv python install "${PYTHON_VERSION}" \
    && UV_PYTHON_INSTALL_DIR=/opt/python uv venv /opt/venv --python "${PYTHON_VERSION}"
ENV PATH=/opt/venv/bin:/usr/lib/ccache:$PATH \
    VIRTUAL_ENV=/opt/venv \
    CCACHE_DIR=/ccache \
    SQLITE_WORKTREE_ROOT=/wt

# 网络慢时可指定镜像源：make env PIP_INDEX_URL=https://...
ARG PIP_INDEX_URL=https://pypi.org/simple
# requirements.lock 当约束用：版本固定在实验时的那一套（结构指纹要求 sqlglot==30.39.0）。
COPY requirements.txt requirements.lock /tmp/
RUN UV_HTTP_TIMEOUT=120 uv pip install --python /opt/venv/bin/python \
        --index-url "$PIP_INDEX_URL" -r /tmp/requirements.txt -c /tmp/requirements.lock

# 仓库从 Windows 宿主机挂载进来，属主不同；放行 Git 的 safe.directory 检查。
RUN git config --system --add safe.directory '*' \
    && git config --system core.autocrlf false

WORKDIR /work
CMD ["bash"]
