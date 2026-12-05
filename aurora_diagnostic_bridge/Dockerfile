FROM python:3.12-slim-trixie
RUN apt-get update \
    && apt-get install -y --no-install-recommends adb \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN /usr/bin/adb version > /app/adb-version
COPY diagnostics.py web.py test_bridge.py /app/aurora_diagnostic_bridge/
RUN python -m unittest -v aurora_diagnostic_bridge.test_bridge
ENV PYTHONDONTWRITEBYTECODE=1
CMD ["python", "-u", "-m", "aurora_diagnostic_bridge.web"]
