FROM python:3.12-slim
WORKDIR /app
COPY relay_server.py /app/relay_server.py
ENV A2A_BIND_HOST=0.0.0.0
EXPOSE 8765
CMD ["python", "/app/relay_server.py"]
