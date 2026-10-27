BestSpace สำหรับ Ubuntu 22.04 ขึ้นไป (64 บิต)

วิธีใช้
1. แตกไฟล์ BestSpace-Ubuntu.tar.gz ไว้ในโฟลเดอร์ที่เขียนได้ เช่น ~/ หรือแฟลชไดรฟ์
   (คลิกขวา > Extract Here หรือ  tar xzf BestSpace-Ubuntu.tar.gz)
   (โปรแกรมเก็บตู้ ไฟล์กุญแจ และค่าตั้งไว้ข้างตัวโปรแกรม)
2. ดับเบิลคลิก BestSpace หรือรันในเทอร์มินัล: ./BestSpace
   ถ้าเปิดไม่ได้ ให้คลิกขวา > Properties > ติ๊ก "Allow executing file as program"
3. เพิ่มในเมนูแอป (ไม่บังคับ): ./install-shortcut.sh
4. เสียงในวิดีโอ: ถ้าไม่มีเสียง ให้ติดตั้ง  sudo apt install libportaudio2

ตรวจไฟล์ว่าไม่ถูกแก้: sha256sum -c SHA256SUMS.txt  (รันในโฟลเดอร์นี้)
