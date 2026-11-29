#!/usr/bin/env python3
"""Native controller; the employee only needs the prepared application."""
# ruff: noqa: SIM115
# Child log handles and windowed stdout/stderr live until the controller stops.

import argparse
import hashlib
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT / "backend"))


def default_data():
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif os.name == "nt":
        base = Path(
            os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
        )
    else:
        base = Path.home() / ".local" / "share"
    return base / "HiddenOasis" / "pos-training"


def writable_web(source, data):
    marker = source / "pos-training-build.json"
    if (
        not marker.is_file()
        or json.loads(marker.read_text()).get("environment") != "isolated-training"
    ):
        raise RuntimeError(
            "The practice screens are incomplete. Ask your trainer for the full package."
        )
    identity = hashlib.sha256((source / ".next/BUILD_ID").read_bytes()).hexdigest()[:20]
    target = data / ("web-" + identity)
    if target.is_symlink():
        raise RuntimeError("The practice screen folder cannot be a link.")
    if not target.exists():
        with tempfile.TemporaryDirectory(prefix="prepare-", dir=data) as work:
            stage = Path(work) / "web"
            shutil.copytree(source, stage)
            stage.replace(target)
    if not (target / "server.js").is_file():
        raise RuntimeError(
            "The practice screen folder is incomplete. Ask your trainer for help."
        )
    return target


class Services:
    def __init__(self, data):
        self.data = data.expanduser().absolute()
        self.children = []
        self.lock = threading.RLock()
        self.files = []
        self.stopping = threading.Event()
        self.ready = False

    def stop(self):
        self.stopping.set()
        with self.lock:
            for child in self.children:
                if child.poll() is None:
                    child.terminate()
            for child in self.children:
                try:
                    child.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
            for file in self.files:
                file.close()
            self.ready = False

    def start(self):
        original = dict(os.environ)
        from training.safety import configure

        try:
            configure(self.data)
        finally:
            os.environ.clear()
            os.environ.update(original)
        for port in (3430, 8430):
            with socket.socket() as probe:
                if os.name == "nt":
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                else:
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    probe.bind(("127.0.0.1", port))
                except OSError:
                    raise RuntimeError(
                        "POS Training is already open, or a required service is in use. Close the earlier training window and try again."
                    )
        web = writable_web(ROOT / "frontend/.next/standalone", self.data)
        node = ROOT / "runtime" / ("node.exe" if os.name == "nt" else "node")
        if not node.is_file():
            fallback = shutil.which("node")
            if getattr(sys, "frozen", False) or not fallback:
                raise RuntimeError(
                    "The training runtime is incomplete. Ask your trainer for the full package."
                )
            node = Path(fallback)
        nonce = secrets.token_urlsafe(32)
        env = {
            **original,
            "POS_TRAINING_LAUNCH_NONCE": nonce,
            "HOSTNAME": "127.0.0.1",
            "PORT": "3430",
            "NEXT_PUBLIC_POS_TRAINING": "1",
            "NEXT_TELEMETRY_DISABLED": "1",
        }
        env.pop("NODE_OPTIONS", None)
        env.pop("NODE_PATH", None)
        commands = [
            (
                [sys.executable, "--training-api", "--data", str(self.data)]
                if getattr(sys, "frozen", False)
                else [
                    sys.executable,
                    "-m",
                    "training.launch",
                    "--data",
                    str(self.data),
                ],
                (ROOT / "backend") if (ROOT / "backend").is_dir() else ROOT,
            ),
            ([str(node), "server.js"], web),
        ]
        logs = self.data / "logs"
        logs.mkdir(exist_ok=True)
        try:
            for index, (command, cwd) in enumerate(commands):
                if self.stopping.is_set():
                    return
                log = open(
                    logs
                    / ("practice-api.log" if index == 0 else "practice-screens.log"),
                    "a",
                    encoding="utf-8",
                )
                self.files.append(log)
                with self.lock:
                    if self.stopping.is_set():
                        log.close()
                        return
                    self.children.append(
                        subprocess.Popen(
                            command,
                            cwd=cwd,
                            env=env,
                            stdout=log,
                            stderr=log,
                            creationflags=subprocess.CREATE_NO_WINDOW
                            if os.name == "nt"
                            else 0,
                        )
                    )
            for _ in range(180):
                if self.stopping.is_set():
                    return
                if any(child.poll() is not None for child in self.children):
                    raise RuntimeError(
                        "Training could not open. Use the trainer folder to check the saved log."
                    )
                try:
                    with urlopen(
                        "http://127.0.0.1:3430/api/training/catalogue", timeout=1
                    ) as response:
                        payload = json.load(response)
                    if (
                        payload.get("environment") == "isolated-training"
                        and payload.get("instance") == nonce
                    ):
                        self.ready = True
                        return
                except OSError:
                    pass
                time.sleep(0.3)
            raise RuntimeError(
                "Training is taking too long to open. Close it and ask your trainer to check the saved log."
            )
        except BaseException:
            self.stop()
            raise


def main():
    if "--training-api" in sys.argv:
        sys.argv.remove("--training-api")
        from training.launch import main as api_main

        api_main()
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=default_data())
    parser.add_argument("--no-window", action="store_true")
    args = parser.parse_args()
    services = Services(args.data)
    signal.signal(signal.SIGTERM, lambda *_: services.stop())
    signal.signal(signal.SIGINT, lambda *_: services.stop())
    if args.no_window:
        try:
            services.start()
            while services.ready and not services.stopping.wait(1):
                if any(child.poll() is not None for child in services.children):
                    raise RuntimeError("A practice service stopped.")
        finally:
            services.stop()
        return
    import queue
    import tkinter as tk
    from tkinter import messagebox, ttk

    messages = queue.Queue()
    window = tk.Tk()
    window.title("Hidden Oasis POS Training")
    window.geometry("450x270")
    window.resizable(False, False)
    frame = ttk.Frame(window, padding=26)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="POS Training", font=("Arial", 22, "bold")).pack(anchor="w")
    ttk.Label(frame, text="Fictional orders. Saved practice.").pack(
        anchor="w", pady=(7, 20)
    )
    status = tk.StringVar(value="Opening your practice…")
    ttk.Label(frame, textvariable=status, wraplength=390).pack(anchor="w")
    open_button = ttk.Button(
        frame,
        text="Open training",
        state="disabled",
        command=lambda: webbrowser.open("http://127.0.0.1:3430/training"),
    )
    open_button.pack(fill="x", pady=(18, 8))

    def folder():
        if os.name == "nt":
            os.startfile(args.data)
        else:
            subprocess.Popen(
                ["open" if sys.platform == "darwin" else "xdg-open", str(args.data)]
            )

    ttk.Button(frame, text="Trainer folder", command=folder).pack(side="left")

    def close():
        services.stop()
        window.destroy()

    ttk.Button(frame, text="Quit", command=close).pack(side="right")
    window.protocol("WM_DELETE_WINDOW", close)

    def start():
        try:
            services.start()
            messages.put(("ready", "Your practice is ready."))
        except Exception as exc:  # noqa: BLE001 - show a startup error at the GUI boundary
            messages.put(("error", str(exc)))

    threading.Thread(target=start, daemon=True).start()

    def poll():
        try:
            kind, text = messages.get_nowait()
            status.set(text)
            if kind == "ready":
                open_button.configure(state="normal")
                webbrowser.open("http://127.0.0.1:3430/training")
            else:
                messagebox.showerror("POS Training", text)
        except queue.Empty:
            pass
        if services.ready and any(
            child.poll() is not None for child in services.children
        ):
            services.stop()
            status.set(
                "Practice stopped. Your saved work is kept. Close and reopen the application."
            )
            open_button.configure(state="disabled")
        if window.winfo_exists():
            window.after(300, poll)

    window.after(100, poll)
    try:
        window.mainloop()
    finally:
        services.stop()


if __name__ == "__main__":
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    try:
        main()
    except Exception:  # noqa: BLE001 - retain native startup errors without an unhandled GUI dialog
        import traceback

        data = default_data()
        if "--data" in sys.argv:
            data = Path(sys.argv[sys.argv.index("--data") + 1])
        if (data / "training-only.json").is_file() and not data.is_symlink():
            (data / "launcher-error.log").write_text(
                traceback.format_exc(), encoding="utf-8"
            )
        raise SystemExit(1)
