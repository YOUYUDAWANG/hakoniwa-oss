"""进程级 pypdfium2 并发互斥锁（核心底层原语，不归属 Books 域）。"""

from __future__ import annotations

from threading import Lock

# pypdfium2（PDFium C 库）在同一进程内不能多线程并发访问，聊天附件与电子书共用同一把锁。
pdf_lock = Lock()
