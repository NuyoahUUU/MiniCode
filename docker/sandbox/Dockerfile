# Build with the explicit allowlist context documented in phase26 report.
FROM python:3.12-slim
RUN python -m pip install --no-cache-dir pytest==8.4.2 pydantic==2.12.3 typer==0.20.0
COPY minicode /opt/minicode/minicode
ENV PYTHONPATH=/opt/minicode
# Worker is installed into site-packages so python -I cannot import task code.
RUN python -c "import shutil,site; shutil.copytree('/opt/minicode/minicode',site.getsitepackages()[0]+'/minicode')" && rm -rf /opt/minicode
USER 65534:65534
WORKDIR /workspace
