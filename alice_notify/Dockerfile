FROM python:3.12-slim
ARG UPSTREAM_COMMIT=6b2bb9834eb1fb68ed8a90200a9df1e905f1717e
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && git init /opt/alice-notify \
    && git -C /opt/alice-notify remote add origin https://github.com/SelfHarmony/alice-notify.git \
    && git -C /opt/alice-notify fetch --depth 1 origin "$UPSTREAM_COMMIT" \
    && git -C /opt/alice-notify checkout --detach FETCH_HEAD \
    && test "$(git -C /opt/alice-notify rev-parse HEAD)" = "$UPSTREAM_COMMIT" \
    && rm -rf /opt/alice-notify/.git
WORKDIR /opt/alice-notify
RUN pip install --no-cache-dir -e '.[api]' 'qrcode[pil]' \
    && test ! -e .env && ln -s /data/.env .env
COPY ingress.py /opt/ha_ingress.py
COPY scenario_plans.py test_scenario_plans.py /opt/
RUN cd /opt && python -m unittest -v test_scenario_plans && python -m py_compile /opt/ha_ingress.py /opt/scenario_plans.py \
    && python -c "from alice_notify.api.app import app; from alice_notify.quasar import QuasarClient"
ENV SESSION_CACHE_PATH=/data/.session.json \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
CMD ["python", "/opt/ha_ingress.py"]
