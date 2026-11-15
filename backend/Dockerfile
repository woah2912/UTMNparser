FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 UTMN_DATABASE=/data/monitoring.sqlite3
COPY . /app/backend/
EXPOSE 8000
CMD ["python", "-m", "backend.server", "--host", "0.0.0.0", "--port", "8000"]
