"""A tiny Windows window for live input tests, like FixtureApp on macOS.

A search field and a Search button. Prints `RECT <name> x y w h` (physical
pixels of the virtual desktop) for each, then `READY`; prints
`RESULT <text>` whenever a search runs (Search clicked or Enter pressed).
"""
import ctypes
import sys
import tkinter as tk

ctypes.windll.shcore.SetProcessDpiAwareness(2)  # report physical pixels, like freefall
sys.stdout.reconfigure(encoding="utf-8")

root = tk.Tk()
root.title("Freefall FixtureApp")
root.attributes("-topmost", True)
root.geometry("+200+200")
entry = tk.Entry(root, width=30, font=("Segoe UI", 14))
entry.pack(padx=20, pady=(20, 10))
label = tk.Label(root, text="", font=("Segoe UI", 12))


def search(_event=None):
    label["text"] = f"Results for {entry.get()}"
    print("RESULT", entry.get(), flush=True)


button = tk.Button(root, text="Search", font=("Segoe UI", 12), command=search)
button.pack(pady=(0, 10))
label.pack(pady=(0, 20))
entry.bind("<Return>", search)


def ready():
    root.lift()
    root.focus_force()
    entry.focus_set()
    root.update_idletasks()
    for name, w in (("entry", entry), ("button", button)):
        print("RECT", name, w.winfo_rootx(), w.winfo_rooty(), w.winfo_width(), w.winfo_height(), flush=True)
    print("READY", flush=True)


root.after(400, ready)
root.after(30000, root.destroy)  # never outlive a stuck test
root.mainloop()
