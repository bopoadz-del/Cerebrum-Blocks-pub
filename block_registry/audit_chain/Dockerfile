FROM cerebrum-block-base:latest

WORKDIR /app
COPY requirements.txt block.json block.py ./
RUN pip install --no-cache-dir -r requirements.txt
# The audit block's code is in /app/block_registry/audit, and run.py is provided by cerebrum-block-base:latest
ENTRYPOINT ["python", "/app/run.py"]
