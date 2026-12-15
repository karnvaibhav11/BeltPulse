FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 YOLO_OFFLINE=true \
    OMP_NUM_THREADS=4 MKL_NUM_THREADS=4
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0t64 libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 beltguard

COPY requirements.txt .
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.14.1 torchvision==0.29.1 \
    && pip install --no-cache-dir -r requirements.txt

COPY beltpulse/ beltpulse/
COPY conveyorguard/ conveyorguard/
COPY config/demo.json config/conveyors.json config/dipka_site.json config/

RUN install -d -o beltguard -g beltguard /home/beltguard/evidence
USER beltguard
EXPOSE 8081
HEALTHCHECK --interval=10s --timeout=2s --start-period=60s \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8081/api/state', timeout=1).close()"]
ENTRYPOINT ["python", "-m", "beltpulse", "master"]
CMD ["--bind", "0.0.0.0", "--port", "8081", "--conveyorguard", "/assets", "--video", "/assets/replay.mp4", "--evidence-dir", "/home/beltguard/evidence"]
