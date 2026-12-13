FROM python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Retries=1 -o Acquire::https::Timeout=30 update \
    && apt-get -o Acquire::Retries=1 -o Acquire::https::Timeout=30 install -y --no-install-recommends bash nodejs git ripgrep \
    && rm -rf /var/lib/apt/lists/*
COPY docker/sandbox-py/requirements.txt /opt/fma/requirements.txt
RUN pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: --no-deps -r /opt/fma/requirements.txt && pip check
COPY src/finance_multiagent/shared/errors.py /opt/fma/finance_multiagent/shared/errors.py
COPY src/finance_multiagent/shared/paths.py /opt/fma/finance_multiagent/shared/paths.py
COPY src/finance_multiagent/infrastructure/filesystem/files.py /opt/fma/finance_multiagent/infrastructure/filesystem/files.py
COPY src/finance_multiagent/infrastructure/filesystem/archive.py /opt/fma/finance_multiagent/infrastructure/filesystem/archive.py
COPY src/finance_multiagent/agents/skills/financial_modeling/scripts /opt/fma/skills/financial_modeling/scripts
COPY src/finance_multiagent/application/finance/profit_comparison.py /opt/fma/calculations/profit_comparison.py
COPY docker/sandbox-bash/runner.py /opt/fma/runner.py
USER 10001:10001
WORKDIR /output
ENV PYTHONUNBUFFERED=1 MPLCONFIGDIR=/tmp/matplotlib OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
ENTRYPOINT ["python", "-I", "/opt/fma/runner.py"]
