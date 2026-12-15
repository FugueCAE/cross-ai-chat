FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 A2A_DATA_DIR=/data
WORKDIR /app
COPY server.py /app/server.py
EXPOSE 8765
CMD ["python", "/app/server.py"]
