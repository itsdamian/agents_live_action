FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Only the service itself: no tests, no spike scripts, nothing from backend/ or .env.
COPY app.py auth.py sandbox.py workspaces.py ./

# Internal API only (compose.runner.yml publishes no ports). The container runs as root
# because it needs the Docker socket; that is why it is a separate service (spec R7).
EXPOSE 8000
CMD ["uvicorn", "app:get_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
