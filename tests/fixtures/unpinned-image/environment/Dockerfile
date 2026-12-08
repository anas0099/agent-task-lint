FROM python:latest AS tools
RUN pip install build

FROM ubuntu
ENV SERVICE_API_TOKEN=placeholder-not-a-real-token
ARG REGISTRY_PASSWORD
RUN apt-get update && apt-get install -y python3 python3-pip curl \
    && rm -rf /var/lib/apt/lists/*
RUN pip3 install --break-system-packages pytest requests==2.32.3
ADD https://example.com/tools/helper.tar.gz /opt/helper.tar.gz
WORKDIR /app
COPY smoke_check.py /app/smoke_check.py
RUN cd /app && python3 -m pytest -q smoke_check.py
