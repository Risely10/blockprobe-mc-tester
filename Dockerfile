FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends g++ make \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY proxy/ ./proxy/
RUN make -C proxy clean && make -C proxy

COPY db/ ./db/
COPY sql/ ./sql/
COPY probe/ ./probe/
COPY dashboard/ ./dashboard/
COPY tests/ ./tests/

EXPOSE 8501 25577

CMD ["streamlit", "run", "dashboard/app.py", "--server.port=8501", "--server.address=0.0.0.0"]
