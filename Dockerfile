FROM python:3.12-slim
WORKDIR /service
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -m twiggy && mkdir /data && chown twiggy /data
COPY app.py index.html ./
COPY twiggy_genie_v1/ twiggy_genie_v1/
USER twiggy
ENV DB=/data/twiggy.db
EXPOSE 8000
CMD ["uvicorn","app:app","--host","0.0.0.0","--port","8000"]
