FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
COPY translations.py .
COPY sw.js .
COPY templates/ templates/
COPY static/ static/
ENV PORT=7860
EXPOSE 7860
CMD ["python", "app.py"]
