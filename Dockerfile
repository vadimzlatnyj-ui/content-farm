# Контент-ферма на сервере (VPS). Сборка и запуск — см. СЕРВЕР.md
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-venv python3-cairo ffmpeg fontconfig fonts-liberation fonts-dejavu-core \
        ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv --system-site-packages /venv
ENV PATH=/venv/bin:$PATH
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
WORKDIR /app
COPY farm ./farm
COPY run.py config.yaml .env.example ./
COPY ad_default ./ad_default
COPY fonts ./fonts
# Данные (ролики, записи, настройки, ключи) — в /data, чтобы переживали обновления
ENV FARM_HOST=0.0.0.0 FARM_HOME=/data FARM_NO_BROWSER=1 HF_HOME=/data/models PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8000
CMD ["python", "run.py"]
