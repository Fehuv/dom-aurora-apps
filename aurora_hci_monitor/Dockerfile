FROM python:3.14-slim-bookworm
RUN pip install --no-cache-dir dbus-next==0.2.3
WORKDIR /app
COPY monitor.py test_monitor.py classic_preflight.py test_classic_preflight.py /app/aurora_hci_monitor/
RUN python -m compileall -q aurora_hci_monitor && python -m unittest -v aurora_hci_monitor.test_monitor aurora_hci_monitor.test_classic_preflight
CMD ["python", "-u", "-m", "aurora_hci_monitor.monitor"]
