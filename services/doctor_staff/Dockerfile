FROM python:3.11-slim
WORKDIR /app
RUN useradd --create-home appuser
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY common ./common
COPY data ./data
COPY services ./services
RUN chown -R appuser:appuser /app
USER appuser
ENV PYTHONPATH=/app
CMD ["uvicorn", "services.doctor_staff.app.main:app", "--host", "0.0.0.0", "--port", "8003"]
