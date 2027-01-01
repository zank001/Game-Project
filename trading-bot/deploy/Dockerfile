# กล่องนี้มีแค่ Python กับไลบรารี ตัวบอทอยู่ในโฟลเดอร์ของคุณ (ดู docker-compose.yml) แก้ไฟล์หรือลบ STOP.flag ได้จากเครื่องตัวเองตามปกติ
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
WORKDIR /bot
CMD ["python", "desk.py", "run"]
