#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ограничитель скорости интернета — GUI-версия (Windows).

Двойной клик -> UAC -> окно. Лимит ставится на загрузку и отдачу сразу.
Закрытие окна (или кнопка «Выключить») снимает ограничение.
"""

import ctypes
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
import tkinter as tk
from tkinter import ttk

APP_TITLE = "Ограничитель скорости интернета"

_log_q = queue.Queue()


# ---------- утилиты ----------

def parse_speed(s):
    """'5m', '512k', '2g', '100000' -> бит/с."""
    s = str(s).strip().lower()
    for suf, mul in (("gbit", 1e9), ("mbit", 1e6), ("kbit", 1e3),
                     ("g", 1e9), ("m", 1e6), ("k", 1e3)):
        if s.endswith(suf):
            return float(s[:-len(suf)]) * mul
    return float(s)


def human(bps):
    if bps >= 1e9:
        return f"{bps/1e9:g} Гбит/с"
    if bps >= 1e6:
        return f"{bps/1e6:g} Мбит/с"
    return f"{bps/1e3:g} кбит/с"


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def elevate_and_exit():
    """Перезапускаем себя с правами администратора (UAC), окно без консоли."""
    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        target, args = sys.executable, ""
    else:
        target, args = sys.executable, f'"{os.path.abspath(__file__)}"'
    # SW_HIDE = 0 — окно консоли не мигнёт
    ctypes.windll.shell32.ShellExecuteW(None, "runas", target, args, None, 0)
    sys.exit(0)


def repair_windivert_service():
    """Включаем службу драйвера, если антивирус/оптимизатор её отключил."""
    for name in ("WinDivert1.4", "WinDivert", "WinDivert14"):
        try:
            subprocess.run(["sc", "config", name, "start=", "demand"],
                           capture_output=True, text=True, timeout=10)
        except Exception:
            pass


# ---------- токен-бакет (скорость в БАЙТАХ) ----------

class TokenBucket:
    def __init__(self, rate_bps):
        self.rate = float(rate_bps) / 8.0          # байт/с
        self.capacity = max(self.rate * 0.2, 1.0)  # всплеск на 200 мс
        self.tokens = self.capacity
        self.ts = time.perf_counter()
        self.lock = threading.Lock()

    def take(self, size):
        size = int(size)
        if size <= 0:
            return
        while True:
            with self.lock:
                now = time.perf_counter()
                self.tokens = min(self.capacity,
                                  self.tokens + (now - self.ts) * self.rate)
                self.ts = now
                if self.tokens >= size:
                    self.tokens -= size
                    return
                wait = (size - self.tokens) / self.rate
            time.sleep(wait)


# ---------- рабочий поток перехвата (как в консольной версии) ----------

def shape(filt, rate):
    try:
        import pydivert
        bucket = TokenBucket(rate) if rate else None
        with pydivert.WinDivert(filt) as w:
            for pkt in w:
                if bucket:
                    bucket.take(len(pkt.raw))
                w.send(pkt)
    except Exception:
        _log_q.put(f"[{filt}] остановлено:\n{traceback.format_exc()}")


def run_windows(down_bps, up_bps):
    repair_windivert_service()
    filters = ("outbound and !loopback and (ip or ipv6)",
               "inbound and !loopback and (ip or ipv6)")
    rates = (float(up_bps) if up_bps else None,
             float(down_bps) if down_bps else None)
    for f, r in zip(filters, rates):
        threading.Thread(target=shape, args=(f, r), daemon=True).start()


# ---------- GUI ----------

class App:
    def __init__(self, root):
        self.root = root
        root.title(APP_TITLE)
        root.geometry("640x460")
        root.resizable(False, False)

        top = ttk.Frame(root, padding=10)
        top.pack(fill="both", expand=True)

        row = ttk.Frame(top)
        row.pack(fill="x", pady=2)
        ttk.Label(row, text="Скорость (одинаково в обе стороны):").pack(side="left")
        self.entry_common = ttk.Entry(row, width=12)
        self.entry_common.insert(0, "10m")
        self.entry_common.pack(side="left", padx=6)
        ttk.Label(row, text="например: 10m, 512k, 2g").pack(side="left")

        self.same_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="Одинаково в обе стороны",
                        variable=self.same_var,
                        command=self.toggle_mode).pack(anchor="w", pady=2)

        self.row_up = ttk.Frame(top)
        self.row_up.pack(fill="x", pady=2)
        ttk.Label(self.row_up, text="Отдельно на отдачу (up):").pack(side="left")
        self.entry_up = ttk.Entry(self.row_up, width=12, state="disabled")
        self.entry_up.insert(0, "10m")
        self.entry_up.pack(side="left", padx=6)

        btns = ttk.Frame(top)
        btns.pack(pady=6)
        ttk.Button(btns, text="Включить ограничение",
                   command=self.on_enable).pack(side="left", padx=4)
        ttk.Button(btns, text="Выключить",
                   command=self.on_disable).pack(side="left", padx=4)

        self.status = tk.Label(top, text="Ограничение выключено.",
                               fg="#555", anchor="w")
        self.status.pack(fill="x", pady=4)

        ttk.Label(top, text="Лог:").pack(anchor="w")
        self.log_text = tk.Text(top, height=14, wrap="word", state="disabled")
        self.log_text.pack(fill="both", expand=True)

        root.after(100, self._poll_log)

    def toggle_mode(self):
        if self.same_var.get():
            self.entry_up.config(state="disabled")
        else:
            self.entry_up.config(state="normal")

    def log(self, msg):
        self.log_text.config(state="normal")
        self.log_text.insert("end", msg + "\n")
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    def _poll_log(self):
        while True:
            try:
                self.log(_log_q.get_nowait())
            except queue.Empty:
                break
        self.root.after(100, self._poll_log)

    def on_enable(self):
        try:
            down = parse_speed(self.entry_common.get())
            up = down if self.same_var.get() else parse_speed(self.entry_up.get())
        except Exception:
            self.status.config(text="Не понял скорость. Примеры: 10m, 512k, 2g", fg="#a00")
            return

        self.status.config(text=f"Ограничение включено: {human(down)} вниз, "
                                f"{human(up)} вверх.", fg="#060")
        self.log("Внимание: измеритель покажет примерно лимит или чуть ниже — "
                 "сам тест добавляет накладные расходы.")
        self.log(f"Включаю: {human(down)} вниз и {human(up)} вверх...")
        threading.Thread(target=run_windows, args=(down, up), daemon=True).start()

    def on_disable(self):
        # Снимаем лимиты: закрываем процесс — драйвер отпускается, скорость возвращается
        self.status.config(text="Ограничение выключено.", fg="#555")
        os._exit(0)


def main():
    if not is_admin():
        elevate_and_exit()
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()

