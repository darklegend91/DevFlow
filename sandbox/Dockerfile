FROM python:3.12-slim
LABEL io.devflow.test-suites="1"
RUN python -m pip install --no-cache-dir pytest==8.4.2 coverage==7.10.7
COPY run_suite.py /opt/devflow/run_suite.py
WORKDIR /workspace
USER 65534:65534
ENTRYPOINT ["python", "-I", "/opt/devflow/run_suite.py"]
