DESK MONITOR (early version)

Shows on a 0.96" OLED whether Claude Code is working, waiting for you or done,
and optionally the progress of your Bambu Lab printer.
When nothing is running it shows time and date.
Unofficial, not affiliated with Anthropic. Windows only. Free for personal use.
Tried on one ESP32 board with a 0.96" OLED over USB so far, Wi-Fi is untested.
The printer page is new and not yet tried on a real printer. Feedback is welcome.

YOU NEED
- ESP32 board (38-pin DevKit with USB-C fits the case)
- 0.96" OLED, 128x64, I2C, 4 pins (SSD1306)
- 4 female-to-female jumper wires, a USB data cable (not charge-only)
- Python 3.11 or newer: https://www.python.org
- Arduino IDE with the "esp32" boards package by Espressif

WIRING (follow the labels printed on your parts)
  OLED GND -> GND
  OLED VCC -> 3V3   (never 5V)
  OLED SCL -> GPIO 22   (ESP32-C3/S3: 9)
  OLED SDA -> GPIO 21   (ESP32-C3/S3: 8)
Some displays have GND and VCC swapped. Check before you plug in.

SETUP
1. Open firmware/desk_monitor/desk_monitor.ino in the Arduino IDE, choose
   "ESP32 Dev Module" and your port, upload. No extra libraries needed.
2. Close the serial monitor, then double-click start.bat. The board is found
   automatically over USB. Test this before you put everything into the case.
3. Optional: autostart_on.bat starts it hidden with Windows.
4. Optional Wi-Fi (USB only for power): join the network shown on the display
   with your phone, open 192.168.4.1, enter your 2.4 GHz Wi-Fi.
   Anyone on your home network can then send images to the display.

SETTINGS
config.json is created on the first start: address, usb_port (auto, COM5, off),
page_seconds, done_minutes. Restart the program after a change.

BAMBU LAB PRINTER (OPTIONAL)
Fill in these three lines in config.json, all shown on the printer's screen:
  "printer_ip": "192.168.x.x",
  "printer_serial": "...",
  "printer_access_code": "..."
PC and printer must be in the same network. No Bambu account is needed. The
program only listens and can not control the printer. After the start it can
take a few minutes until the first value appears.
config.json then contains your access code: do not pass that file on.

GOOD TO KNOW
- It only reads the local Claude Code files on your PC. Nothing leaves your
  home network.
- Claude Code sessions on this PC only, no normal chats and no cloud sessions.
- The file format is not documented and may change with an update.

YOUR OWN PROJECT
Send 1024 bytes (SSD1306 page format) by HTTP POST to
http://desk-monitor.local/frame, or by USB serial at 115200 baud:
"CMF1" + 1024 bytes + 16-bit sum of the bytes, low byte first.
