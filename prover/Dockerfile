# CoEvoDB 阶段 0 实验 0.3（证明器覆盖面）的镜像：在实验镜像 coevodb-phase0 上加三个证明器。
#
# 构建（在仓库根目录；需要 BuildKit，它会读取同目录的 prover/Dockerfile.dockerignore）：
#   docker build -t coevodb-prover -f prover/Dockerfile .
# 先要按 prover/THIRD_PARTY.md 把三个证明器的源码放到 third_party/ 下并检出固定的提交。
#
# 每个证明器一个构建阶段，互不影响；最终镜像只拷入运行所需的文件：
#   /opt/sqlsolver   SQLSolver fat jar + lib/（libz3.so、libz3java.so）
#   /opt/qed         qed-prover 可执行文件、qed-parser jar
#   /opt/jdk19       QED 解析器要求的 JDK 19（源码用了 Java 19 预览特性）
#   /opt/z3          z3 4.12.4（QED 运行时调用 z3 可执行文件）
#   /opt/cvc5        cvc5 1.0.2（QED 运行时调用）
#   /opt/verieql     VeriEQL artifact（Zenodo 10795614），独立虚拟环境 /opt/verieql-venv

FROM coevodb-phase0 AS base

# ---------------------------------------------------------------- SQLSolver
FROM base AS sqlsolver-build
ARG GRADLE_VERSION=7.3.3
RUN curl -fsSL --retry 5 -o /tmp/gradle.zip \
        "https://services.gradle.org/distributions/gradle-${GRADLE_VERSION}-bin.zip" \
    && unzip -q /tmp/gradle.zip -d /opt && rm /tmp/gradle.zip
ENV PATH=/opt/gradle-${GRADLE_VERSION}/bin:$PATH
COPY third_party/sqlsolver /src/sqlsolver
WORKDIR /src/sqlsolver
RUN gradle --no-daemon -q compileJava && gradle --no-daemon -q fatjar \
    && mkdir -p /opt/sqlsolver/lib \
    && cp build/libs/sqlsolver*.jar /opt/sqlsolver/sqlsolver.jar \
    && cp lib/libz3.so lib/libz3java.so /opt/sqlsolver/lib/ \
    && cp sqlsolver.properties /opt/sqlsolver/

# ---------------------------------------------------------------- QED 共用：z3、cvc5
FROM base AS smt
ARG Z3_VERSION=4.12.4
RUN curl -fsSL --retry 5 -o /tmp/z3.zip \
        "https://github.com/Z3Prover/z3/releases/download/z3-${Z3_VERSION}/z3-${Z3_VERSION}-x64-glibc-2.35.zip" \
    && unzip -q /tmp/z3.zip -d /tmp && mv /tmp/z3-${Z3_VERSION}-x64-glibc-2.35 /opt/z3 && rm /tmp/z3.zip
ARG CVC5_VERSION=1.0.2
RUN mkdir -p /opt/cvc5/bin \
    && curl -fsSL --retry 5 -o /opt/cvc5/bin/cvc5 \
        "https://github.com/cvc5/cvc5/releases/download/cvc5-${CVC5_VERSION}/cvc5-Linux" \
    && chmod 755 /opt/cvc5/bin/cvc5

# ---------------------------------------------------------------- QED prover（Rust nightly）
FROM smt AS qed-build
RUN apt-get update && apt-get install -y --no-install-recommends clang libclang-dev pkg-config \
    && rm -rf /var/lib/apt/lists/*
# 官方 flake.lock 里 fenix 的时间是 2023-10-30，取同日的 nightly。
# 不用 rustup：它的下载没有整体超时，在本机网络下两次卡死。直接从 static.rust-lang.org 下载
# 该日 nightly 的 rustc、rust-std、cargo 三个组件（curl 带超时和重试），核对 .sha256 后用 install.sh 安装。
ARG RUST_DATE=2023-10-30
ENV CARGO_HOME=/opt/cargo PATH=/opt/rust/bin:/opt/cargo/bin:$PATH
RUN set -e; mkdir -p /tmp/rust && cd /tmp/rust; \
    for c in rustc rust-std cargo; do \
        f="$c-nightly-x86_64-unknown-linux-gnu.tar.xz"; \
        curl -fsSL --retry 10 --retry-all-errors --connect-timeout 20 --speed-limit 10000 --speed-time 60 \
            -o "$f" "https://static.rust-lang.org/dist/${RUST_DATE}/$f"; \
        curl -fsSL --retry 10 --retry-all-errors --max-time 60 -o "$f.sha256" "https://static.rust-lang.org/dist/${RUST_DATE}/$f.sha256"; \
        echo "$(cut -d' ' -f1 "$f.sha256")  $f" | sha256sum -c -; \
        tar -xJf "$f"; "./$c-nightly-x86_64-unknown-linux-gnu/install.sh" --prefix=/opt/rust >/dev/null; \
    done; \
    cd / && rm -rf /tmp/rust && rustc --version && cargo --version
ENV CARGO_NET_RETRY=10 CARGO_HTTP_TIMEOUT=120 CARGO_NET_GIT_FETCH_WITH_CLI=true
COPY third_party/qed/prover /src/qed-prover
WORKDIR /src/qed-prover
ENV BINDGEN_EXTRA_CLANG_ARGS="-I/opt/z3/include" \
    LIBRARY_PATH=/opt/z3/bin \
    LD_LIBRARY_PATH=/opt/z3/bin \
    RUSTFLAGS="-L /opt/z3/bin"
RUN cargo build --release --locked \
    && mkdir -p /opt/qed && cp target/release/qed-prover /opt/qed/

# ---------------------------------------------------------------- QED parser（Java 19 + Maven）
FROM base AS qedparser-build
ARG JDK19_URL=https://github.com/adoptium/temurin19-binaries/releases/download/jdk-19.0.2%2B7/OpenJDK19U-jdk_x64_linux_hotspot_19.0.2_7.tar.gz
RUN mkdir -p /opt/jdk19 && curl -fsSL --retry 5 "$JDK19_URL" | tar -xz -C /opt/jdk19 --strip-components=1
ARG MAVEN_VERSION=3.9.6
RUN curl -fsSL --retry 5 \
        "https://archive.apache.org/dist/maven/maven-3/${MAVEN_VERSION}/binaries/apache-maven-${MAVEN_VERSION}-bin.tar.gz" \
        | tar -xz -C /opt
COPY third_party/qed/parser /src/qed-parser
WORKDIR /src/qed-parser
RUN JAVA_HOME=/opt/jdk19 /opt/apache-maven-${MAVEN_VERSION}/bin/mvn -q -B -DskipTests package \
    && mkdir -p /opt/qed && cp target/qed-parser-1.0-SNAPSHOT-jar-with-dependencies.jar /opt/qed/qed-parser.jar

# ---------------------------------------------------------------- VeriEQL（Python 3.11）
# artifact 的 Dockerfile 用 python:3.11 + requirements.txt，再用它改过的 z3py 覆盖 z3 包。
# requirements.txt 没有固定 z3-solver 版本，这里固定为 artifact 发布（2024-03-07）前的 4.12.6.0。
FROM base AS verieql-build
COPY third_party/verieql/src/VeriEQL-artifact-evaluation/verieql /opt/verieql
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN UV_PYTHON_INSTALL_DIR=/opt/python uv venv /opt/verieql-venv --python 3.11 \
    && UV_HTTP_TIMEOUT=120 uv pip install --python /opt/verieql-venv/bin/python --index-url "$PIP_INDEX_URL" \
        z3-solver==4.12.6.0 mo-sql-parsing==8.205.22260 setuptools==69.1.1 ujson ordered_set lark tqdm pyyaml prettytable \
    && cp -f /opt/verieql/refined_z3py/*.py /opt/verieql-venv/lib/python3.11/site-packages/z3/ \
    && chmod -R a+rwX /opt/verieql

# ---------------------------------------------------------------- 最终镜像
FROM smt AS final
COPY --from=sqlsolver-build /opt/sqlsolver /opt/sqlsolver
COPY --from=qed-build /opt/qed/qed-prover /opt/qed/qed-prover
COPY --from=qedparser-build /opt/qed/qed-parser.jar /opt/qed/qed-parser.jar
COPY --from=qedparser-build /opt/jdk19 /opt/jdk19
COPY --from=verieql-build /opt/verieql /opt/verieql
COPY --from=verieql-build /opt/verieql-venv /opt/verieql-venv

ENV SQLSOLVER_HOME=/opt/sqlsolver \
    QED_HOME=/opt/qed \
    QED_JAVA=/opt/jdk19/bin/java \
    VERIEQL_HOME=/opt/verieql \
    VERIEQL_PYTHON=/opt/verieql-venv/bin/python \
    PATH=/opt/z3/bin:/opt/cvc5/bin:$PATH
WORKDIR /work
CMD ["bash"]
