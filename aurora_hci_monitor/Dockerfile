FROM python:3.14-slim-bookworm
WORKDIR /app
COPY monitor.py test_monitor.py /app/aurora_hci_monitor/
RUN python -m compileall -q aurora_hci_monitor && python -m unittest -v aurora_hci_monitor.test_monitor
CMD ["python", "-u", "-m", "aurora_hci_monitor.monitor"]
