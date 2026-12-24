FROM cerebrum-block-base:latest

WORKDIR /app
COPY requirements.txt block.json block.py ./
COPY ifcmodels ./ifcmodels
RUN pip install --no-cache-dir -r requirements.txt
# run.py and block_registry/, with the code of bim_extractor and drawing_qto, are provided by cerebrum-block-base:latest
ENTRYPOINT ["python", "/app/run.py"]
