FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 UTMN_DATABASE=/data/monitoring.sqlite3
COPY requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt
COPY . /app/backend/
EXPOSE 8000
CMD ["uvicorn", "backend.server:app", "--host", "0.0.0.0", "--port", "8000"]
