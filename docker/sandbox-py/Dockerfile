FROM python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
COPY requirements.txt /opt/fma/requirements.txt
RUN pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: --no-deps -r /opt/fma/requirements.txt \
    && pip check
COPY runner.py /opt/fma/runner.py
USER 10001:10001
WORKDIR /output
ENV PYTHONUNBUFFERED=1 MPLCONFIGDIR=/tmp/matplotlib OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
ENTRYPOINT ["python", "-I", "/opt/fma/runner.py"]
