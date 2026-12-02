FROM python:3.12-slim-bookworm
RUN pip install --no-cache-dir dbus-next==0.2.3
COPY probe.py /probe.py
CMD ["python", "-u", "/probe.py"]
