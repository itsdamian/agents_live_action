FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py ledger.py rules.py ./

# The two folders are volumes; a new volume takes over the owner set here.
RUN useradd --uid 10001 --no-create-home gateway \
    && install -d -o gateway -g gateway -m 700 /data \
    && install -d -o gateway -g gateway -m 755 /run/gateway-secret
USER gateway

# 8080: the sessions. 8081: the backend (shared secret). Neither port is published.
EXPOSE 8080 8081
CMD ["python", "app.py"]
