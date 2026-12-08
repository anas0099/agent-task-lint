FROM python:3.12-slim-bookworm
RUN pip install --no-cache-dir pytest==8.3.4
WORKDIR /app
COPY data/ /app/data/
COPY notes/ /app/notes/
COPY tests/ /app/tests/
COPY solution/solve.sh /app/solve.sh
