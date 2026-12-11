FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY bench ./bench
RUN pip install --no-cache-dir .

EXPOSE 4747
CMD ["bench", "--host", "0.0.0.0", "--port", "4747"]
