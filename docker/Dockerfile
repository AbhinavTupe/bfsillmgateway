# Bump to the current python:3.11.x-slim tag and verify with a clean image build.
FROM python:3.11.15-slim

WORKDIR /app

COPY constraints.txt ./
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir -c constraints.txt .

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]
