# Smart Study Clock — System Integration

```mermaid
flowchart TD
    A[ESP32 sensors] -->|HTTP POST| C[Pi gateway]
    B[Pi camera and distance sensor] --> D[Detection process]
    D -->|HTTP POST| C
    D --> E[Servo]
    C --> F[Firebase]
    C --> G[Discord alerts]
    F --> H[Dashboard]
```

## Message flow

| Component | Input and output |
| --- | --- |
| ESP32 | ส่ง JSON ไปที่ `POST /data` โดยมี `node_id`, `seq`, สถานะการอ่าน และค่าจากเซนเซอร์ |
| `gateway/prototype01.py` | ประมวลผลกล้องและระยะ สั่ง servo ตาม countdown และส่ง `person`, `face`, `phone`, `phone_seconds`, `face_seconds`, `distance_cm` พร้อม header `X-Sensor-Source: detection` |
| `gateway/gateway.py` | จับคู่ข้อความ ESP กับ detection และเขียนไปที่ `sensor_logs/<key>` โดยเก็บข้อมูลใน `esp` และ `detection` พร้อม `timestamp` แบบ Unix seconds |
| Dashboard | อ่าน `sensor_logs` แล้วเลือก record ล่าสุดมาแสดงค่าจาก ESP32 |

## Run order

1. รัน `gateway.py` บน Pi และตั้งค่า Firebase ตาม `gateway/README.md`
2. เปิด ESP32 ที่ตั้ง URL ให้ชี้ไปที่ IP ของ Pi ใน LAN และ path `/data`
3. รัน `prototype01.py` บน Pi ที่ต่อกล้อง เซนเซอร์ระยะ และ servo ตามขาที่ระบุใน source สคริปต์ใช้ `requests`, `gpiozero`, `ultralytics` ที่มี YOLOE และ OpenCV ที่มี `FaceDetectorYN` เตรียมไฟล์ `face_detection_yunet_2023mar.onnx` ข้างสคริปต์และ weights `yoloe-26n-seg.pt` ให้ runtime โหลดได้
4. เช็กว่ามี record ที่มีทั้ง `esp` และ `detection` ใน Firebase แล้วเปิด Dashboard จาก `dashboard/`

ให้ผู้ทำ integration ตรวจผังและคำสั่งกับเครื่องเดโมของทีมก่อน commit
