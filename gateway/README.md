# Gateway & Cloud

บน Raspberry Pi ติดตั้ง dependencies ด้วย `python3 -m pip install -r gateway/requirements.txt` ใน Python environment ของโปรเจกต์ แล้วรัน `python3 gateway/gateway.py` จาก root ของ repo

Gateway รับ `POST /data` ที่พอร์ต 5000 ตั้งค่า `FIREBASE_URL` ใน `gateway.py` เป็น URL ของ path `sensor_logs.json` ใน Firebase ของทีม หากจะใช้ Discord ให้ตั้ง `DISCORD_WEBHOOK_URL` เป็น environment variable บน Pi แล้วทดสอบด้วย `python3 gateway/gateway.py --test-discord`

Gateway จับคู่ข้อความ ESP32 กับข้อความ detection จาก Pi แล้วค่อยส่ง record ไป Firebase ดังนั้นต้องเปิดทั้งสองฝั่งจึงจะมีข้อมูลคู่ใหม่ขึ้น Dashboard
