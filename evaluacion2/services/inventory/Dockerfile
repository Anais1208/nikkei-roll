FROM python:3.12-slim
WORKDIR /srv
COPY services/inventory/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY common ./common
COPY services/inventory/app ./app
ENV PYTHONPATH=/srv
RUN useradd --system app && chown -R app /srv
USER app
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
