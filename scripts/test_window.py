"""Our own target window for the click test. Its state is exposed in the window title,
which UI Automation reads: "SCOGO-TEST idle", then "SCOGO-TEST clicked N".

On start it prints one JSON line: the button rectangle in physical screen pixels, the window
handle and the process id, so the click script knows exactly where to click and what to expect.
"""
import ctypes
import json
import os
import tkinter as tk

ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # before Tk starts

root = tk.Tk()
root.title("SCOGO-TEST idle")
root.geometry("+600+300")
root.attributes("-topmost", True)  # stay above other windows during the test
count = {"n": 0}


def on_click() -> None:
    count["n"] += 1
    root.title(f"SCOGO-TEST clicked {count['n']}")


btn = tk.Button(root, text="TARGET", width=20, height=4, command=on_click)
btn.pack(padx=60, pady=60)


def report() -> None:
    root.update_idletasks()
    print(json.dumps({"hwnd": int(root.wm_frame(), 16), "pid": os.getpid(),
                      "x": btn.winfo_rootx(), "y": btn.winfo_rooty(),
                      "w": btn.winfo_width(), "h": btn.winfo_height()}), flush=True)


root.after(500, report)
root.after(120_000, root.destroy)  # never outlive the test by more than 2 minutes
root.mainloop()
