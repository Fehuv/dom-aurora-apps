FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends bluez && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir dbus-next==0.2.3
WORKDIR /app
COPY diagnostics.py hid.py hogp.py web.py panel.html panel.js test_lifecycle.py /app/aurora_bt_remote/
RUN python -m compileall -q aurora_bt_remote && python -c 'from aurora_bt_remote import hid, web' && python -m unittest -v aurora_bt_remote.test_lifecycle
CMD ["python", "-u", "-m", "aurora_bt_remote.hid"]
