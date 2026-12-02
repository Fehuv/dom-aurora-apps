FROM python:3.14-slim-bookworm
COPY monitor.py /monitor.py
RUN python -m py_compile /monitor.py && python /monitor.py --self-test
CMD ["python", "-u", "/monitor.py"]
