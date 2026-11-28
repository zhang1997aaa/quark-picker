FROM python:3.13-slim

WORKDIR /app

RUN pip install --no-cache-dir \
      -i https://pypi.tuna.tsinghua.edu.cn/simple \
      flask requests

COPY app.py /app/app.py

ENV PORT=5010 \
    CONFIG_PATH=/data/config.json

VOLUME ["/data"]
EXPOSE 5010

CMD ["python", "app.py"]
