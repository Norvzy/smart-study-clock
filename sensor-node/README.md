# ESP32 Sensor Node

`main.cpp` คือไฟล์เฟิร์มแวร์จาก `main(1).cpp` ในชุดต้นทาง นำไปวางเป็น source ของโปรเจกต์ ESP32 Arduino ที่ทีมใช้ หากใช้ PlatformIO ให้วางเป็น `src/main.cpp` ในโปรเจกต์นั้น

คัดลอก `secrets.example.h` เป็น `secrets.h` ในเครื่อง วางข้าง `main.cpp` แล้วใส่ค่า Wi-Fi, URL ของ Pi ที่ลงท้ายด้วย `:5000/data` และค่า OTA ของทีม เก็บ `secrets.h` ไว้ในเครื่อง

ไลบรารีภายนอกที่ใช้คือ ArduinoJson 7, OneWire และ DallasTemperature ส่วน WiFi, HTTPClient และ ArduinoOTA ใช้จาก ESP32 Arduino core
