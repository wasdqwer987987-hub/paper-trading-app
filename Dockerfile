FROM python:3.12-slim
WORKDIR /app
COPY app.py schema.sql ./
COPY static ./static
ENV APP_DB=/data/trading.db
EXPOSE 8080
CMD ["python3", "app.py", "--host", "0.0.0.0", "--port", "8080"]
