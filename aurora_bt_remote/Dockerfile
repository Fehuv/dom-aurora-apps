FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends bluez && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir dbus-next==0.2.3
COPY probe.py hid.py /
RUN python -m py_compile /probe.py /hid.py && python -c 'import sys; sys.path.insert(0,"/"); import hid'
CMD ["python", "-u", "/hid.py"]
