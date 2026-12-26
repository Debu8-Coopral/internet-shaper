#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ограничитель скорости интернета для всей ОС (Windows, WinDivert).

Запуск двойным кликом: окно UAC -> «Да».
Ограничение действует, пока открыто окно программы.
"""
import ctypes
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, scrolledtext


# ---------- права администратора ----------

def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def elevate_and_exit():
    params = " ".join(f'"{a}"' for a in sys.argv)
    ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, None, 1)
    sys.exit(0)


# ---------- парсинг скорости ----------

def parse_speed(s):
    """'10m', '512k', '2g', '100000' -> бит/с."""
    s = str(s).strip().lower().replace(",", ".")
    for suf, mul in (("gbit", 1e9), ("mbit", 1e6), ("kbit", 1e3),
                     ("g", 1e9), ("m", 1e6), ("k", 1e3)):
        if s.endswith(suf):
            return float(s[:-len(suf)]) * mul
    return float(s)


def fmt_human(bps):
    if bps >= 1e9:
        return f"{bps/1e9:g} Гбит/с"
    if bps >= 1e6:
        return f"{bps/1e6:g} Мбит/с"
    return f"{bps/1e3:g} кбит/с"


# ---------- токен-бакет (ИСПРАВЛЕНО: биты -> байты) ----------

class TokenBucket:
    """Пропускает трафик ровно с заданной скоростью.

    ВНИМАНИЕ: внутри всё считается в БАЙТАХ, rate_bps переводится в байты/с.
    Раньше из-за подмены единиц скорость была ровно в 8 раз выше заданной.
    """

    def __init__(self, rate_bps):
        self.rate = rate_bps / 8.0            # байт в секунду
        self.capacity = self.rate * 0.2       # всплеск ~200 мс
        self.tokens = self.capacity
        self.ts = time.perf_counter()
        self.cv = threading.Condition()

    def take(self, size):
        with self.cv:
            while True:
                now = time.perf_counter()
                self.tokens = min(self.capacity,
                                  self.tokens + (now - self.ts) * self.rate)
                self.ts = now
                if self.tokens >= size:
                    self.tokens -= size
                    return
                self.cv.wait((size - self.tokens) / self.rate)


# ---------- починка службы WinDivert (ошибка 1058) ----------

def fix_windivert_service(log):
    for name in ("WinDivert1.4", "WinDivert"):
        try:
            r = subprocess.run(["sc", "config", name, "start=", "demand"],
                               capture_output=True, text=True)
            if r.returncode == 0:
                log(f"Служба {name} включена (start=demand).")
        except Exception as e:
            log(f"Не удалось настроить службу {name}: {e}")


# ---------- перехват трафика ----------

def shape(filter_str, rate_bps, log, stop_event):
    try:
        import pydivert
    except ImportError:
        log("Не найден пакет pydivert. Установите: pip install pydivert")
        return

    bucket = TokenBucket(rate_bps) if rate_bps else None
    try:
        with pydivert.WinDivert(filter_str) as w:
            log(f"Перехват запущен: {filter_str}")
            while not stop_event.is_set():
                try:
                    pkt = w.recv(timeout=1)
                except Exception:
                    continue
                if pkt is None:
                    continue
                if bucket:
                    bucket.take(len(pkt.raw))
                try:
                    w.send(pkt)
                except Exception:
                    pass
    except Exception as e:
        log(f"[{filter_str}] остановлено: {e}")


def start_shaping(down_bps, up_bps, log):
    fix_windivert_service(log)
    stop_event = threading.Event()
    jobs = (
        ("outbound and !loopback and (ip or ipv6)", up_bps),
        ("inbound and !loopback and (ip or ipv6)", down_bps),
    )
    threads = []
    for filt, rate in jobs:
        t = threading.Thread(target=shape, args=(filt, rate, log, stop_event),
                             daemon=True)
        t.start()
        threads.append(t)
    return stop_event


# ---------- GUI ----------

class App:
    def __init__(self, root):
        self.root = root
        root.title("Ограничитель скорости интернета")
        root.geometry("560x430")
        root.resizable(False, False)

        frm = ttk.Frame(root, padding=14)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="Скорость (одинаково в обе стороны):",
                  font=("Segoe UI", 10)).grid(row=0, column=0, sticky="w")
        self.speed_var = tk.StringVar(value="10m")
        ttk.Entry(frm, textvariable=self.speed_var, width=14,
                  font=("Consolas", 11)).grid(row=0, column=1, padx=8, sticky="w")
        ttk.Label(frm, text="например: 10m, 512k, 2g").grid(row=0, column=2, sticky="w")

        self.same_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(frm, text="Одинаково в обе стороны",
                        variable=self.same_var,
                        command=self.toggle_up).grid(row=1, column=0, columnspan=2,
                                                     sticky="w", pady=(8, 2))

        ttk.Label(frm, text="Отдельно на отдачу (up):").grid(row=2, column=0,
                                                             sticky="w")
        self.up_var = tk.StringVar(value="10m")
        self.up_entry = ttk.Entry(frm, textvariable=self.up_var, width=14,
                                  font=("Consolas", 11), state="disabled")
        self.up_entry.grid(row=2, column=1, padx=8, sticky="w", pady=4)

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=3, pady=12, sticky="w")
        self.btn_on = ttk.Button(btns, text="Включить ограничение",
                                 command=self.turn_on)
        self.btn_on.pack(side="left", padx=(0, 8))
        self.btn_off = ttk.Button(btns, text="Выключить", command=self.turn_off,
                                  state="disabled")
        self.btn_off.pack(side="left")

        self.status_var = tk.StringVar(value="Готово к работе.")
        ttk.Label(frm, textvariable=self.status_var,
                  font=("Segoe UI", 10, "bold")).grid(row=4, column=0,
                                                      columnspan=3, sticky="w")

        ttk.Label(frm, text="Лог:").grid(row=5, column=0, sticky="w", pady=(6, 2))
        self.log_box = scrolledtext.ScrolledText(frm, height=12, width=66,
                                                 font=("Consolas", 9),
                                                 state="disabled")
        self.log_box.grid(row=6, column=0, columnspan=3, sticky="nsew")

        frm.columnconfigure(2, weight=1)
        frm.rowconfigure(6, weight=1)

        self.stop_event = None
        self.log("Учтите: измеритель скорости покажет чуть выше лимита —")
        self.log("это нормально, сам тест добавляет накладные расходы.")

    def log(self, text):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", text + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def toggle_up(self):
        state = "normal" if not self.same_var.get() else "disabled"
        self.up_entry.configure(state=state)

    def turn_on(self):
        try:
            down = parse_speed(self.speed_var.get())
        except ValueError:
            self.log("Не понял скорость. Примеры: 10m, 512k, 2g.")
            return
        up = down if self.same_var.get() else parse_speed(self.up_var.get())

        if self.stop_event is not None:
            self.stop_event.set()
            self.stop_event = None
            time.sleep(0.7)  # даём старым потокам отпустить драйвер

        self.status_var.set(
            f"Ограничение включено: {fmt_human(down)} вниз, {fmt_human(up)} вверх.")
        self.log(f"Включаю: {fmt_human(down)} вниз, {fmt_human(up)} вверх...")
        self.stop_event = start_shaping(down, up, self.log)
        self.btn_off.configure(state="normal")

    def turn_off(self):
        if self.stop_event is not None:
            self.stop_event.set()
            self.stop_event = None
        self.status_var.set("Ограничение выключено. Скорость без лимитов.")
        self.log("Ограничение выключено.")
        self.btn_off.configure(state="disabled")

    def on_close(self):
        if self.stop_event is not None:
            self.stop_event.set()
        self.root.after(300, self.root.destroy)


def main():
    if not is_admin():
        elevate_and_exit()
        return
    root = tk.Tk()
    app = App(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
