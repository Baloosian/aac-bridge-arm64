import atexit
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, ttk
import winsound

import pyperclip
import pystray
import requests
from PIL import Image, ImageDraw

# --- Paden (werkt zowel als .py en als PyInstaller .exe) ---
BASE_DIR = (
    os.path.dirname(sys.executable)
    if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
VOICES_DIR = os.path.join(BASE_DIR, "voices")
CACHE_DIR = os.path.join(BASE_DIR, "model_cache")
TTS_EXE = os.path.join(BASE_DIR, "pocket-tts.exe")
API_URL = "http://localhost:8000/tts"
NO_VOICE = "Geen stem (uit)"

os.makedirs(VOICES_DIR, exist_ok=True)
os.makedirs(CACHE_DIR, exist_ok=True)

# --- Instellingen laden ---
config_exists = os.path.exists(CONFIG_FILE)
config = {"stopcode": "[EINDE]", "voice_file": ""}
if config_exists:
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            config.update(json.load(f))
    except Exception:
        pass

tts_process = None
loaded_voice = object()
tray_icon = None
server_lock = threading.Lock()


# --- Achtergrond TTS-server ---
def stop_tts_server():
    global tts_process
    if tts_process and tts_process.poll() is None:
        tts_process.terminate()
        try:
            tts_process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            tts_process.kill()
    tts_process = None


atexit.register(stop_tts_server)


def start_tts_server():
    global tts_process, loaded_voice
    with server_lock:
        stop_tts_server()

        voice_file = config.get("voice_file", "")
        if not voice_file:
            loaded_voice = ""
            return

        voice_path = os.path.join(VOICES_DIR, voice_file)
        if not os.path.exists(TTS_EXE) or not os.path.exists(voice_path):
            loaded_voice = ""
            return

        env = os.environ.copy()
        env["HF_HOME"] = CACHE_DIR
        if os.listdir(CACHE_DIR) and not env.get("HF_TOKEN"):
            env["HF_HUB_OFFLINE"] = "1"

        cmd = [
            TTS_EXE, "serve",
            "--language", "dutch",
            "--quantize",
            "--default-voice", voice_path,
        ]

        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW

        tts_process = subprocess.Popen(cmd, env=env, startupinfo=si, cwd=BASE_DIR)
        loaded_voice = voice_file


# --- Spraak & Klembord ---
def fix_wav_header(data: bytes) -> bytes:
    buf = bytearray(data)
    if len(buf) >= 44 and buf[:4] == b"RIFF":
        struct.pack_into("<I", buf, 4, len(buf) - 8)
        pos = buf.find(b"data", 12)
        if pos != -1 and pos + 8 <= len(buf):
            struct.pack_into("<I", buf, pos + 4, len(buf) - (pos + 8))
    return bytes(buf)


def speak_text(text):
    try:
        res = requests.post(API_URL, files={"text": (None, text)}, timeout=30)
        if res.status_code == 200 and res.content:
            winsound.PlaySound(fix_wav_header(res.content), winsound.SND_MEMORY)
    except requests.RequestException:
        pass


def monitor_clipboard():
    last_text = ""
    while True:
        time.sleep(0.2)
        try:
            text = pyperclip.paste().strip()
            # Geen stem geselecteerd: niets doen en klembord bijhouden zodat oude tekst later niet afspeelt
            if not config.get("voice_file"):
                last_text = text
                continue

            stopcode = config.get("stopcode", "").strip()
            if stopcode and text.endswith(stopcode) and text != last_text:
                last_text = text
                clean_text = text[:-len(stopcode)].strip()
                if clean_text:
                    speak_text(clean_text)
        except Exception:
            pass


# --- System Tray ---
def create_tray_icon():
    img = Image.new("RGB", (64, 64), color=(0, 120, 215))
    draw = ImageDraw.Draw(img)
    draw.text((14, 24), "AAC", fill=(255, 255, 255))
    return img


def show_settings(icon=None, item=None):
    global tray_icon
    if tray_icon:
        tray_icon.stop()
        tray_icon = None
    root.after(0, restore_window)


def restore_window():
    stop_countdown()
    refresh_voices()
    root.deiconify()
    root.lift()
    root.focus_force()


def quit_app(icon=None, item=None):
    if tray_icon:
        tray_icon.stop()
    stop_tts_server()
    os._exit(0)


def hide_to_tray():
    global tray_icon
    root.withdraw()
    menu = pystray.Menu(
        pystray.MenuItem("Instellingen", show_settings, default=True),
        pystray.MenuItem("Afsluiten", quit_app),
    )
    tray_icon = pystray.Icon("AAC_TTS", create_tray_icon(), "AAC TTS Bridge", menu)
    threading.Thread(target=tray_icon.run, daemon=True).start()


# --- GUI ---
root = tk.Tk()
root.title("AAC TTS Instellingen")
root.geometry("500x330")
root.resizable(False, False)
root.attributes("-topmost", True)

countdown_sec = 3
countdown_active = True


def stop_countdown(event=None):
    global countdown_active
    if countdown_active:
        countdown_active = False
        lbl_status.config(text="Automatisch verbergen gestopt.", fg="gray")


root.bind("<Button-1>", stop_countdown)
root.bind("<Key>", stop_countdown)


def tick_countdown():
    global countdown_sec
    if not countdown_active:
        return
    if countdown_sec > 0:
        lbl_status.config(
            text=f"Verdwijnt naar achtergrond in {countdown_sec} sec... (klik om aan te passen)",
            fg="red",
        )
        countdown_sec -= 1
        root.after(1000, tick_countdown)
    else:
        apply_and_hide()


def refresh_voices():
    valid_ext = (".wav", ".safetensors", ".mp3")
    files = sorted(f for f in os.listdir(VOICES_DIR) if f.lower().endswith(valid_ext))
    options = [NO_VOICE] + files
    cb_voices["values"] = options

    current = cb_voices.get()
    if not current:
        saved = config.get("voice_file", "")
        if saved in files:
            current = saved
        elif not config_exists and files:
            current = files[0]
        else:
            current = NO_VOICE

    cb_voices.set(current if current in options else NO_VOICE)


def import_voice():
    stop_countdown()
    paths = filedialog.askopenfilenames(
        title="Kies stemkloon-bestand(en)",
        filetypes=[("Stemprofielen & Audio", "*.wav *.safetensors *.mp3")],
    )
    if not paths:
        return
    for path in paths:
        shutil.copy2(path, os.path.join(VOICES_DIR, os.path.basename(path)))
    refresh_voices()
    lbl_status.config(
        text=f"{len(paths)} bestand(en) opgeslagen. Selecteer de stem in de lijst.",
        fg="green",
    )


def apply_and_hide():
    stop_countdown()
    config["stopcode"] = entry_stopcode.get().strip()
    selected = cb_voices.get().strip()
    config["voice_file"] = "" if selected == NO_VOICE else selected
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)

    if config["voice_file"] != loaded_voice or (config["voice_file"] and tts_process is None):
        threading.Thread(target=start_tts_server, daemon=True).start()

    hide_to_tray()


root.protocol("WM_DELETE_WINDOW", apply_and_hide)

tk.Label(root, text="Stopzincode:").pack(pady=(15, 2))
entry_stopcode = tk.Entry(root, width=25, justify="center")
entry_stopcode.insert(0, config.get("stopcode", "[EINDE]"))
entry_stopcode.pack()

# Stemselectie en knop in een grid voor nette uitlijning
frame_voice = tk.Frame(root)
frame_voice.pack(pady=(15, 0))

tk.Label(frame_voice, text="Actieve stem (kies uit lijst):").grid(
    row=0, column=0, padx=(0, 14), pady=(0, 4)
)
cb_voices = ttk.Combobox(frame_voice, state="readonly", width=28)
cb_voices.grid(row=1, column=0, padx=(0, 14), sticky="n")

tk.Button(frame_voice, text="Stem toevoegen", command=import_voice).grid(
    row=1, column=1
)
tk.Label(
    frame_voice,
    text="De stem moet een mono 24 kHz WAV-bestand zijn van 5-10 sec",
    fg="#555555",
    font=("Segoe UI", 8),
    wraplength=185,
    justify="center",
).grid(row=2, column=1, pady=(4, 0))

tk.Button(
    root, text="Klaar", command=apply_and_hide, width=18, bg="#0078D7", fg="white"
).pack(pady=(18, 6))

lbl_status = tk.Label(root, text="", fg="red")
lbl_status.pack()

frame_footer = tk.Frame(root)
frame_footer.pack(side="bottom", pady=(0, 8))
tk.Label(
    frame_footer,
    text="Spraakmodel: Pocket TTS by Kyutai (CC-BY-4.0)",
    fg="gray",
    font=("Segoe UI", 8),
).pack()
tk.Label(
    frame_footer,
    text="Copyright: Bas Gerris 2026",
    fg="gray",
    font=("Segoe UI", 8),
).pack()


# --- Start ---
if __name__ == "__main__":
    refresh_voices()
    selected = cb_voices.get().strip()
    config["voice_file"] = "" if selected == NO_VOICE else selected
    threading.Thread(target=start_tts_server, daemon=True).start()
    threading.Thread(target=monitor_clipboard, daemon=True).start()
    tick_countdown()
    root.mainloop()